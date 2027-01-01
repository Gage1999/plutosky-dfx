/*
 * The hardware thread: a worker that runs queued jobs one at a time, in arrival order,
 * and polls the hardware between them while asked to
 */
// for CPU affinity
#define _GNU_SOURCE
#include "hwthread.h"

#include <pthread.h>
#include <sched.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

// not CPU 0: the USB interrupt runs there, and a send from it first does a download's waiting network work
#define REALTIME_CPU 1

struct hw_job {
	hw_job_fn run;
	void *argument;
	bool started, done;
	// a posted job has no waiter and is freed by the worker
	bool posted;
	struct hw_job *next;
};

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t job_queued;
static pthread_cond_t job_done;
static struct hw_job *queue_head, *queue_tail;
static bool stopping;
static pthread_t worker;
static hw_poll_fn poll_hardware;
static unsigned poll_interval_ms;

static struct timespec deadline_after_ms(unsigned ms)
{
	struct timespec deadline;

	clock_gettime(CLOCK_MONOTONIC, &deadline);
	deadline.tv_sec += ms / 1000;
	deadline.tv_nsec += (long)(ms % 1000) * 1000000L;
	if (deadline.tv_nsec >= 1000000000L) {
		deadline.tv_sec++;
		deadline.tv_nsec -= 1000000000L;
	}
	return deadline;
}

static void wait_for_job(bool poll_again)
{
	struct timespec deadline;

	if (!poll_again) {
		pthread_cond_wait(&job_queued, &lock);
		return;
	}
	deadline = deadline_after_ms(poll_interval_ms);
	pthread_cond_timedwait(&job_queued, &lock, &deadline);
}

static void enqueue_locked(struct hw_job *job)
{
	if (queue_tail)
		queue_tail->next = job;
	else
		queue_head = job;
	queue_tail = job;
	pthread_cond_signal(&job_queued);
}

/* Take a job that has not started out of the queue */
static void unlink_locked(struct hw_job *job)
{
	struct hw_job *previous = NULL;

	for (struct hw_job *entry = queue_head; entry; previous = entry, entry = entry->next) {
		if (entry != job)
			continue;
		if (previous)
			previous->next = job->next;
		else
			queue_head = job->next;
		if (queue_tail == job)
			queue_tail = previous;
		return;
	}
}

static void *worker_main(void *unused)
{
	bool poll_again = false;

	(void)unused;
	hwthread_set_realtime("hardware thread");
	pthread_mutex_lock(&lock);
	while (queue_head || !stopping) {
		struct hw_job *job = queue_head;

		if (job) {
			queue_head = job->next;
			if (!queue_head)
				queue_tail = NULL;
			job->started = true;
			pthread_mutex_unlock(&lock);
			job->run(job->argument);
			pthread_mutex_lock(&lock);
			if (job->posted) {
				free(job);
			} else {
				job->done = true;
				pthread_cond_broadcast(&job_done);
			}
		}
		if (poll_hardware) {
			pthread_mutex_unlock(&lock);
			poll_again = poll_hardware() != 0;
			pthread_mutex_lock(&lock);
		}
		if (!queue_head && !stopping)
			wait_for_job(poll_again);
	}
	pthread_mutex_unlock(&lock);
	return NULL;
}

void hwthread_set_poll(hw_poll_fn poll, unsigned interval_ms)
{
	poll_hardware = poll;
	poll_interval_ms = interval_ms;
}

int hwthread_start(void)
{
	pthread_condattr_t attributes;

	// the monotonic clock: a wall clock step must not stretch or cut the poll interval
	pthread_condattr_init(&attributes);
	pthread_condattr_setclock(&attributes, CLOCK_MONOTONIC);
	pthread_cond_init(&job_queued, &attributes);
	pthread_cond_init(&job_done, &attributes);
	pthread_condattr_destroy(&attributes);
	stopping = false;
	return pthread_create(&worker, NULL, worker_main, NULL);
}

void hwthread_stop(void)
{
	pthread_mutex_lock(&lock);
	stopping = true;
	pthread_cond_signal(&job_queued);
	pthread_mutex_unlock(&lock);
	pthread_join(worker, NULL);
}

void hwthread_call(hw_job_fn run, void *argument)
{
	// the job lives on the caller's stack, so the caller must not return before done is set
	struct hw_job job = {.run = run, .argument = argument};

	pthread_mutex_lock(&lock);
	enqueue_locked(&job);
	while (!job.done)
		pthread_cond_wait(&job_done, &lock);
	pthread_mutex_unlock(&lock);
}

bool hwthread_call_within(hw_job_fn run, void *argument, unsigned wait_ms)
{
	// on the caller's stack, as in hwthread_call: it leaves only once done, or unlinked before it started
	struct hw_job job = {.run = run, .argument = argument};
	struct timespec deadline = deadline_after_ms(wait_ms);
	bool ran = true;

	pthread_mutex_lock(&lock);
	enqueue_locked(&job);
	while (!job.done) {
		if (job.started) {
			pthread_cond_wait(&job_done, &lock);
		} else if (pthread_cond_timedwait(&job_done, &lock, &deadline) != 0 && !job.started) {
			unlink_locked(&job);
			ran = false;
			break;
		}
	}
	pthread_mutex_unlock(&lock);
	return ran;
}

int hwthread_post(hw_job_fn run, void *argument)
{
	struct hw_job *job = calloc(1, sizeof(*job));

	if (!job)
		return -1;
	job->run = run;
	job->argument = argument;
	job->posted = true;
	pthread_mutex_lock(&lock);
	enqueue_locked(job);
	pthread_mutex_unlock(&lock);
	return 0;
}

void hwthread_set_realtime(const char *who)
{
	static bool warned;
	struct sched_param priority = {.sched_priority = HWTHREAD_REALTIME_PRIORITY};
	int result = pthread_setschedparam(pthread_self(), SCHED_FIFO, &priority);
	cpu_set_t cpus;

	if (result == 0) {
		CPU_ZERO(&cpus);
		CPU_SET(REALTIME_CPU, &cpus);
		pthread_setaffinity_np(pthread_self(), sizeof(cpus), &cpus);
		return;
	}
	// one warning for all threads: without the privilege every sender thread would repeat it
	if (!__atomic_exchange_n(&warned, true, __ATOMIC_RELAXED))
		fprintf(stderr, "%s: running without real-time priority: %s\n", who, strerror(result));
}

