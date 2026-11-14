/*
 * The hardware thread: a worker that runs queued jobs one at a time, in arrival order
 */
#include "hwthread.h"

#include <pthread.h>
#include <stdbool.h>
#include <stddef.h>

struct hw_job {
	hw_job_fn run;
	void *argument;
	bool done;
	struct hw_job *next;
};

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t job_queued = PTHREAD_COND_INITIALIZER;
static pthread_cond_t job_done = PTHREAD_COND_INITIALIZER;
static struct hw_job *queue_head, *queue_tail;
static bool stopping;
static pthread_t worker;

static void *worker_main(void *unused)
{
	(void)unused;
	pthread_mutex_lock(&lock);
	for (;;) {
		while (!queue_head && !stopping)
			pthread_cond_wait(&job_queued, &lock);
		if (!queue_head)
			break;
		struct hw_job *job = queue_head;
		queue_head = job->next;
		if (!queue_head)
			queue_tail = NULL;
		pthread_mutex_unlock(&lock);
		job->run(job->argument);
		pthread_mutex_lock(&lock);
		job->done = true;
		pthread_cond_broadcast(&job_done);
	}
	pthread_mutex_unlock(&lock);
	return NULL;
}

int hwthread_start(void)
{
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
