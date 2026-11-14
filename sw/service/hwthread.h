/*
 * The hardware thread: the one thread allowed to call the hardware layer
 * Other threads hand it a job and wait for it to finish
 */
#ifndef HWTHREAD_H
#define HWTHREAD_H

typedef void (*hw_job_fn)(void *argument);

int hwthread_start(void);
void hwthread_stop(void);

/* Run job(argument) on the hardware thread and return when it has finished; jobs run in arrival order */
void hwthread_call(hw_job_fn job, void *argument);

#endif
