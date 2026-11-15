/*
 * The hardware thread: the one thread allowed to call the hardware layer
 * Other threads hand it a job and wait for it to finish
 */
#ifndef HWTHREAD_H
#define HWTHREAD_H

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

#endif
