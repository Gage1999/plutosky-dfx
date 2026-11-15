/*
 * The hardware thread: a worker that runs queued jobs one at a time, in arrival order,
 * and polls the hardware between them while asked to
 */
#include "hwthread.h"

#include <pthread.h>
#include <stdbool.h>
#include <stddef.h>
#include <time.h>

struct hw_job {
	hw_job_fn run;
	void *argument;
	bool done;
	struct hw_job *next;
};

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t job_queued;
static pthread_cond_t job_done = PTHREAD_COND_INITIALIZER;
static struct hw_job *queue_head, *queue_tail;
static bool stopping;
static pthread_t worker;
static hw_poll_fn poll_hardware;
static unsigned poll_interval_ms;

static void wait_for_job(bool poll_again)
{
	struct timespec deadline;

	if (!poll_again) {
		pthread_cond_wait(&job_queued, &lock);
		return;
	}
	clock_gettime(CLOCK_MONOTONIC, &deadline);
	deadline.tv_nsec += (long)poll_interval_ms * 1000000L;
	if (deadline.tv_nsec >= 1000000000L) {
		deadline.tv_sec++;
		deadline.tv_nsec -= 1000000000L;
	}
	pthread_cond_timedwait(&job_queued, &lock, &deadline);
}

static void *worker_main(void *unused)
{
	bool poll_again = false;

	(void)unused;
	pthread_mutex_lock(&lock);
	while (queue_head || !stopping) {
		struct hw_job *job = queue_head;

		if (job) {
			queue_head = job->next;
			if (!queue_head)
				queue_tail = NULL;
			pthread_mutex_unlock(&lock);
			job->run(job->argument);
			pthread_mutex_lock(&lock);
			job->done = true;
			pthread_cond_broadcast(&job_done);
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
	if (queue_tail)
		queue_tail->next = &job;
	else
		queue_head = &job;
	queue_tail = &job;
	pthread_cond_signal(&job_queued);
	while (!job.done)
		pthread_cond_wait(&job_done, &lock);
	pthread_mutex_unlock(&lock);
}
