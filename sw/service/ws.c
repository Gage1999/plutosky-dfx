/*
 * WebSocket fan-out
 * Every client has a sender thread and a bounded queue: binary frames are dropped and counted when
 * the queue is full, JSON events are never dropped and a client that cannot take them is closed
 */
#include "ws.h"

#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "api.h"
#include "hwthread.h"
#include "hw.h"
#include "status.h"

// each open WebSocket holds one of the web server's worker threads, so the count stays well below the pool
#define CLIENT_MAX 4
#define FRAME_QUEUE_MAX 32
#define EVENT_QUEUE_MAX 16
#define QUEUE_MAX (FRAME_QUEUE_MAX + EVENT_QUEUE_MAX)
#define FRAME_POOL_SIZE 64
#define FRAME_BUFFER_BYTES (WS_HEADER_BYTES + HW_FRAME_BYTES_MAX)
#define FRAME_INTERVAL_NS 50000000LL
#define STATUS_INTERVAL_S 1
// a slot whose handshake never finished is taken back after this long
#define RESERVATION_NS 15000000000LL
#define FRAME_TYPE_OFFSET 2
#define SERVICE_FLAGS_OFFSET 3
// streams a client is paced for: the module's and the static spectrum's
#define STREAM_COUNT 2
#define FLAG_CLIENT_DROPPED (1u << 0)
#define FLAG_RATE_LIMITED (1u << 1)

struct ws_frame {
	int references;
	unsigned bytes;
	uint8_t data[FRAME_BUFFER_BYTES];
};

struct queue_item {
	struct ws_frame *frame;
	uint8_t service_flags;
	char *text;
};

struct client {
	bool used, stopping, failed;
	// a slot is held from the connect callback on: the ready callback, which fills it, runs only after the handshake
	const struct mg_connection *reserved_for;
	int64_t reserved_until_ns;
	struct mg_connection *connection;
	pthread_t sender;
	pthread_cond_t wake;
	struct queue_item queue[QUEUE_MAX];
	int head, count, frames_queued, events_queued;
	bool dropped_since_sent, limited_since_sent[STREAM_COUNT];
	int64_t next_frame_ns[STREAM_COUNT];
	uint8_t send_buffer[FRAME_BUFFER_BYTES];
};

// one lock covers the client table, every queue, the frame pool and the counters
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static struct client clients[CLIENT_MAX];
static struct ws_frame frame_pool[FRAME_POOL_SIZE];
static char *epoch_text[STREAM_COUNT];
static uint64_t frames_sent, frames_dropped;
static pthread_t ticker;
static pthread_cond_t ticker_wake;
static bool ticker_stopping;

static int64_t now_ns(void)
{
	struct timespec now;

	clock_gettime(CLOCK_MONOTONIC, &now);
	return (int64_t)now.tv_sec * 1000000000LL + now.tv_nsec;
}

static void release_frame_locked(struct ws_frame *frame)
{
	frame->references--;
}

/* Append to a client's queue; the caller has checked there is room for this kind of item */
static void enqueue_locked(struct client *client, struct queue_item item)
{
	client->queue[(client->head + client->count) % QUEUE_MAX] = item;
	client->count++;
	if (item.frame)
		client->frames_queued++;
	else
		client->events_queued++;
	pthread_cond_signal(&client->wake);
}

/* Queue a copy of a text message; a client with no room for events is marked failed and will be closed */
static void enqueue_text_locked(struct client *client, const char *text)
{
	char *copy;

	if (client->failed)
		return;
	if (client->events_queued >= EVENT_QUEUE_MAX || !(copy = strdup(text))) {
		client->failed = true;
		pthread_cond_signal(&client->wake);
		return;
	}
	enqueue_locked(client, (struct queue_item){.text = copy});
}

static void broadcast_text_locked(const char *text)
{
	for (int i = 0; i < CLIENT_MAX; i++) {
		if (clients[i].used)
			enqueue_text_locked(&clients[i], text);
	}
}

static void *sender_main(void *argument)
{
	struct client *client = argument;

	// a frame reaches the socket at the audio path's priority, ahead of a recording's download
	hwthread_set_realtime("websocket sender");
	pthread_mutex_lock(&lock);
	for (;;) {
		struct queue_item item;
		int result;

		while (client->count == 0 && !client->stopping && !client->failed)
			pthread_cond_wait(&client->wake, &lock);
		if (client->stopping || client->failed)
			break;
		item = client->queue[client->head];
		client->head = (client->head + 1) % QUEUE_MAX;
		client->count--;
		if (item.frame) {
			unsigned bytes = item.frame->bytes;

			// copied out so the per-client flags can be set and the pool buffer returned before the write
			memcpy(client->send_buffer, item.frame->data, bytes);
			client->send_buffer[SERVICE_FLAGS_OFFSET] = item.service_flags;
			client->frames_queued--;
			release_frame_locked(item.frame);
			pthread_mutex_unlock(&lock);
			result = mg_websocket_write(client->connection, MG_WEBSOCKET_OPCODE_BINARY,
						    (const char *)client->send_buffer, bytes);
			pthread_mutex_lock(&lock);
			if (result > 0)
				frames_sent++;
		} else {
			client->events_queued--;
			pthread_mutex_unlock(&lock);
			result = mg_websocket_write(client->connection, MG_WEBSOCKET_OPCODE_TEXT, item.text,
						    strlen(item.text));
			free(item.text);
			pthread_mutex_lock(&lock);
		}
		if (result <= 0)
			client->failed = true;
	}
	if (client->failed && !client->stopping) {
		// asks the peer to close; the web server's thread then ends the connection and calls the close handler
		pthread_mutex_unlock(&lock);
		mg_websocket_write(client->connection, MG_WEBSOCKET_OPCODE_CONNECTION_CLOSE, NULL, 0);
		pthread_mutex_lock(&lock);
	}
	pthread_mutex_unlock(&lock);
	return NULL;
}

/* Clients that are fully connected; a slot only reserved is not one yet */
static int count_clients_locked(void)
{
	int count = 0;

	for (int i = 0; i < CLIENT_MAX; i++)
		count += clients[i].used;
	return count;
}

static int handle_connect(const struct mg_connection *connection, void *unused)
{
	struct client *client = NULL;
	int64_t now = now_ns();

	(void)unused;
	pthread_mutex_lock(&lock);
	for (int i = 0; i < CLIENT_MAX && !client; i++) {
		if (!clients[i].used && (!clients[i].reserved_for || now > clients[i].reserved_until_ns))
			client = &clients[i];
	}
	if (client) {
		client->reserved_for = connection;
		client->reserved_until_ns = now + RESERVATION_NS;
	}
	pthread_mutex_unlock(&lock);
	if (!client) {
		api_send_error((struct mg_connection *)connection, 409, "busy", "every WebSocket slot is in use");
		return 1;
	}
	return 0;
}

static void handle_ready(struct mg_connection *connection, void *unused)
{
	cJSON *hello = cJSON_CreateObject();
	cJSON *status = status_build();
	struct client *client = NULL;
	char *text;

	(void)unused;
	cJSON_AddStringToObject(hello, "type", "hello");
	if (status)
		cJSON_AddItemToObject(hello, "status", status);
	else
		cJSON_AddNullToObject(hello, "status");
	text = cJSON_PrintUnformatted(hello);
	cJSON_Delete(hello);

	pthread_mutex_lock(&lock);
	for (int i = 0; i < CLIENT_MAX && !client; i++) {
		if (!clients[i].used && clients[i].reserved_for == connection)
			client = &clients[i];
	}
	if (client && text) {
		memset(client, 0, sizeof(*client));
		client->used = true;
		client->connection = connection;
		pthread_cond_init(&client->wake, NULL);
		enqueue_text_locked(client, text);
		for (int stream = 0; stream < STREAM_COUNT; stream++) {
			if (epoch_text[stream])
				enqueue_text_locked(client, epoch_text[stream]);
		}
		if (pthread_create(&client->sender, NULL, sender_main, client) != 0) {
			client->used = false;
			client = NULL;
		}
	} else {
		if (client)
			client->reserved_for = NULL;
		client = NULL;
	}
	mg_set_user_connection_data(connection, client);
	pthread_mutex_unlock(&lock);
	free(text);
	if (!client)
		mg_websocket_write(connection, MG_WEBSOCKET_OPCODE_CONNECTION_CLOSE, NULL, 0);
}

static int handle_data(struct mg_connection *connection, int bits, char *data, size_t length, void *unused)
{
	struct client *client = mg_get_user_connection_data(connection);
	bool keep;

	(void)data;
	(void)length;
	(void)unused;
	if (!client || (bits & 0xF) == MG_WEBSOCKET_OPCODE_CONNECTION_CLOSE)
		return 0;
	pthread_mutex_lock(&lock);
	keep = !client->failed;
	pthread_mutex_unlock(&lock);
	return keep;
}

static void handle_close(const struct mg_connection *connection, void *unused)
{
	struct client *client = mg_get_user_connection_data(connection);

	(void)unused;
	if (!client)
		return;
	pthread_mutex_lock(&lock);
	client->stopping = true;
	pthread_cond_signal(&client->wake);
	pthread_mutex_unlock(&lock);
	pthread_join(client->sender, NULL);

	pthread_mutex_lock(&lock);
	while (client->count > 0) {
		struct queue_item item = client->queue[client->head];

		client->head = (client->head + 1) % QUEUE_MAX;
		client->count--;
		if (item.frame)
			release_frame_locked(item.frame);
		free(item.text);
	}
	pthread_cond_destroy(&client->wake);
	client->used = false;
	pthread_mutex_unlock(&lock);
}

static void *ticker_main(void *unused)
{
	struct timespec deadline;

	(void)unused;
	pthread_mutex_lock(&lock);
	while (!ticker_stopping) {
		bool anyone = count_clients_locked() > 0;

		pthread_mutex_unlock(&lock);
		if (anyone) {
			cJSON *event = status_event_build();

			if (event)
				ws_broadcast_event(event);
		}
		pthread_mutex_lock(&lock);
		clock_gettime(CLOCK_MONOTONIC, &deadline);
		deadline.tv_sec += STATUS_INTERVAL_S;
		while (!ticker_stopping && pthread_cond_timedwait(&ticker_wake, &lock, &deadline) == 0)
			;
	}
	pthread_mutex_unlock(&lock);
	return NULL;
}

void ws_start(struct mg_context *context)
{
	pthread_condattr_t attributes;

	pthread_condattr_init(&attributes);
	pthread_condattr_setclock(&attributes, CLOCK_MONOTONIC);
	pthread_cond_init(&ticker_wake, &attributes);
	pthread_condattr_destroy(&attributes);
	ticker_stopping = false;
	pthread_create(&ticker, NULL, ticker_main, NULL);
	mg_set_websocket_handler(context, "/ws", handle_connect, handle_ready, handle_data, handle_close, NULL);
}

void ws_stop(void)
{
	pthread_mutex_lock(&lock);
	ticker_stopping = true;
	pthread_cond_signal(&ticker_wake);
	pthread_mutex_unlock(&lock);
	pthread_join(ticker, NULL);
	for (int stream = 0; stream < STREAM_COUNT; stream++) {
		free(epoch_text[stream]);
		epoch_text[stream] = NULL;
	}
}

void ws_broadcast_event(cJSON *event)
{
	char *text = cJSON_PrintUnformatted(event);

	cJSON_Delete(event);
	if (!text)
		return;
	pthread_mutex_lock(&lock);
	broadcast_text_locked(text);
	pthread_mutex_unlock(&lock);
	free(text);
}

/* Broadcast an event that starts or ends a stream; a start is kept for later clients, an end forgets it */
static void change_epoch(int stream, cJSON *event, bool keep)
{
	char *text = cJSON_PrintUnformatted(event);

	cJSON_Delete(event);
	pthread_mutex_lock(&lock);
	free(epoch_text[stream]);
	epoch_text[stream] = keep ? text : NULL;
	if (text)
		broadcast_text_locked(text);
	pthread_mutex_unlock(&lock);
	if (!keep)
		free(text);
}

void ws_begin_epoch(cJSON *epoch_event)
{
	change_epoch(0, epoch_event, true);
}

void ws_end_epoch(cJSON *end_event)
{
	change_epoch(0, end_event, false);
}

void ws_begin_spectrum_epoch(cJSON *epoch_event)
{
	change_epoch(1, epoch_event, true);
}

void ws_end_spectrum_epoch(cJSON *end_event)
{
	change_epoch(1, end_event, false);
}

struct ws_frame *ws_frame_alloc(uint8_t **data)
{
	struct ws_frame *frame = NULL;

	pthread_mutex_lock(&lock);
	for (int i = 0; i < FRAME_POOL_SIZE && !frame; i++) {
		if (frame_pool[i].references == 0)
			frame = &frame_pool[i];
	}
	if (frame)
		frame->references = 1;
	else
		frames_dropped += (uint64_t)count_clients_locked();
	pthread_mutex_unlock(&lock);
	if (frame)
		*data = frame->data;
	return frame;
}

void ws_frame_publish(struct ws_frame *frame, unsigned bytes, bool paced)
{
	int stream = frame->data[FRAME_TYPE_OFFSET] == WS_FRAME_TYPE_SPECTRUM ? 1 : 0;
	int64_t now = now_ns();

	pthread_mutex_lock(&lock);
	frame->bytes = bytes;
	for (int i = 0; i < CLIENT_MAX; i++) {
		struct client *client = &clients[i];
		uint8_t flags = 0;

		if (!client->used || client->failed)
			continue;
		if (paced && now < client->next_frame_ns[stream]) {
			client->limited_since_sent[stream] = true;
			continue;
		}
		if (client->frames_queued >= FRAME_QUEUE_MAX) {
			client->dropped_since_sent = true;
			frames_dropped++;
			continue;
		}
		if (client->dropped_since_sent)
			flags |= FLAG_CLIENT_DROPPED;
		if (client->limited_since_sent[stream])
			flags |= FLAG_RATE_LIMITED;
		client->dropped_since_sent = false;
		client->limited_since_sent[stream] = false;
		// paced from the schedule, not the last arrival: frames arriving at exactly
		// the limit would otherwise lose every one that timing jitter brings early
		if (paced)
			client->next_frame_ns[stream] += FRAME_INTERVAL_NS;
		if (client->next_frame_ns[stream] < now)
			client->next_frame_ns[stream] = now;
		frame->references++;
		enqueue_locked(client, (struct queue_item){.frame = frame, .service_flags = flags});
	}
	release_frame_locked(frame);
	pthread_mutex_unlock(&lock);
}

void ws_get_counters(struct ws_counters *counters)
{
	pthread_mutex_lock(&lock);
	counters->clients = (unsigned)count_clients_locked();
	counters->frames_sent = frames_sent;
	counters->frames_dropped = frames_dropped;
	pthread_mutex_unlock(&lock);
}
