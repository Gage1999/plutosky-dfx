/*
 * The hardware thread: the one thread allowed to call the hardware layer
 * Other threads hand it a job and wait for it to finish
 */
#ifndef HWTHREAD_H
#define HWTHREAD_H

#include <stdbool.h>

// how long a request may wait behind a module switch before it is answered busy
#define HWTHREAD_QUEUE_LIMIT_MS 5000
// the audio path's real-time priority: below the recorder's capture thread, above every normal thread
#define HWTHREAD_REALTIME_PRIORITY 40

typedef void (*hw_job_fn)(void *argument);
typedef int (*hw_poll_fn)(void);

/*
 * Register work the hardware thread does on its own between jobs; call before hwthread_start
 * poll runs after every job, and again every interval_ms for as long as it returns nonzero
 */
void hwthread_set_poll(hw_poll_fn poll, unsigned interval_ms);

int hwthread_start(void);
void hwthread_stop(void);

/* Run job(argument) on the hardware thread and return when it has finished; jobs run in arrival order */
void hwthread_call(hw_job_fn job, void *argument);

/*
 * As hwthread_call, but give up if the job has not started within wait_ms: it is then taken out of
 * the queue unrun and false is returned. A job that has started is always waited for
 */
bool hwthread_call_within(hw_job_fn job, void *argument, unsigned wait_ms);

/* Queue job(argument) and return at once; argument must stay valid until the job has run */
int hwthread_post(hw_job_fn job, void *argument);

/*
 * Raise the calling thread to HWTHREAD_REALTIME_PRIORITY and keep it off the CPU that does the network work;
 * without the privilege it warns once and runs on
 */
void hwthread_set_realtime(const char *who);

#endif
