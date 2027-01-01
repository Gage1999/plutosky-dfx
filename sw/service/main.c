/*
 * PlutoSky device service entry point: options, start-up order and shutdown
 */
#include <getopt.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "api.h"
#include "capture.h"
#include "civetweb.h"
#include "hw.h"
#include "hwthread.h"
#include "manifest.h"
#include "mode.h"
#include "resume.h"
#include "spectrum.h"
#include "status.h"
#include "stream.h"
#include "ws.h"

#define STREAM_POLL_INTERVAL_MS 2

/* Hardware thread poll for both streams; nonzero while either runs */
static int poll_streams(void)
{
	int module = stream_poll();

	return spectrum_poll() | module;
}

static void usage(const char *program)
{
	fprintf(stderr,
		"usage: %s --dfx-manifest <file> [--listen <address:port>] [--ui-dir <dir>]\n"
		"          [--bundle-manifest <file>] [--default-profile <name>] [--resume-file <file>]\n"
		"  --dfx-manifest     DFX manifest listing the loadable modules (required)\n"
		"  --listen           address and port to serve on (default 127.0.0.1:8080)\n"
		"  --ui-dir           directory holding the UI bundle; without it only the API is served\n"
		"  --bundle-manifest  SD bundle manifest, for the firmware revision in the status reply\n"
		"  --default-profile  profile loaded and started when the service starts (default " MODE_ROLLBACK_PROFILE ")\n"
		"  --resume-file      file that keeps the loaded module; if it is there at the start, that module is loaded instead\n",
		program);
}

int main(int argc, char **argv)
{
	static const struct option long_options[] = {
		{"dfx-manifest", required_argument, NULL, 'm'},
		{"listen", required_argument, NULL, 'l'},
		{"ui-dir", required_argument, NULL, 'u'},
		{"bundle-manifest", required_argument, NULL, 'b'},
		{"default-profile", required_argument, NULL, 'p'},
		{"resume-file", required_argument, NULL, 'r'},
		{"help", no_argument, NULL, 'h'},
		{0},
	};
	static struct manifest manifest;
	const char *manifest_path = NULL, *listen = "127.0.0.1:8080", *ui_dir = NULL, *bundle_manifest = NULL;
	const char *default_profile = MODE_ROLLBACK_PROFILE;
	const char *server_options[24];
	struct mg_callbacks callbacks = {0};
	struct mg_context *context;
	char error[160];
	sigset_t signals;
	int option, count = 0, signal_number;

	while ((option = getopt_long(argc, argv, "", long_options, NULL)) != -1) {
		switch (option) {
		case 'm': manifest_path = optarg; break;
		case 'l': listen = optarg; break;
		case 'u': ui_dir = optarg; break;
		case 'b': bundle_manifest = optarg; break;
		case 'p': default_profile = optarg; break;
		case 'r': resume_init(optarg); break;
		default:
			usage(argv[0]);
			return option == 'h' ? 0 : 2;
		}
	}
	if (!manifest_path || optind != argc) {
		usage(argv[0]);
		return 2;
	}
	if (manifest_load(manifest_path, &manifest, error, sizeof(error)) != 0) {
		// not fatal: the page still serves the radio and the spectrum, and shows this reason
		fprintf(stderr, "%s\n", error);
		snprintf(manifest.problem, sizeof(manifest.problem), "%s", error);
	}

	// blocked before any thread starts so every thread inherits the mask and only sigwait sees them
	sigemptyset(&signals);
	sigaddset(&signals, SIGINT);
	sigaddset(&signals, SIGTERM);
	pthread_sigmask(SIG_BLOCK, &signals, NULL);
	signal(SIGPIPE, SIG_IGN);

	if (hw_open(&(struct hw_options){.dfx_manifest_path = manifest_path}) != 0) {
		fprintf(stderr, "cannot open the hardware layer\n");
		return 1;
	}
	stream_init(&manifest);
	hwthread_set_poll(poll_streams, STREAM_POLL_INTERVAL_MS);
	if (hwthread_start() != 0) {
		fprintf(stderr, "cannot start the hardware thread\n");
		return 1;
	}
	mode_init(&manifest);
	spectrum_init();
	capture_init(&manifest);
	status_init(&(struct service_config){.manifest = &manifest, .bundle_manifest_path = bundle_manifest});

	server_options[count++] = "listening_ports";
	server_options[count++] = listen;
	server_options[count++] = "num_threads";
	server_options[count++] = "8";
	// without pings the web server closes a WebSocket whose client has sent nothing for one timeout
	server_options[count++] = "enable_websocket_ping_pong";
	server_options[count++] = "yes";
	server_options[count++] = "websocket_timeout_ms";
	server_options[count++] = "10000";
	server_options[count++] = "request_timeout_ms";
	server_options[count++] = "10000";
	// a WebSocket frame is two writes: without this its tail waits for the client to confirm the rest
	server_options[count++] = "tcp_nodelay";
	server_options[count++] = "1";
	server_options[count++] = "enable_directory_listing";
	server_options[count++] = "no";
	if (ui_dir) {
		server_options[count++] = "document_root";
		server_options[count++] = ui_dir;
	}
	server_options[count] = NULL;

	mg_init_library(0);
	context = mg_start(&callbacks, NULL, server_options);
	if (!context) {
		fprintf(stderr, "cannot start the web server on %s\n", listen);
		hwthread_stop();
		hw_close();
		return 1;
	}
	api_register(context);
	ws_start(context);
	printf("plutosky-service %s (%s backend) listening on %s\n", SERVICE_BUILD_ID, hw_backend_name(), listen);
	fflush(stdout);
	mode_load_first(default_profile);

	sigwait(&signals, &signal_number);
	// a recording ends first: its download holds a web thread that mg_stop would wait for
	capture_shutdown();
	// then connections, so no client is left; then the status ticker, which uses the hardware thread
	mg_stop(context);
	mg_exit_library();
	ws_stop();
	stream_shutdown();
	spectrum_shutdown();
	hwthread_stop();
	hw_close();
	return 0;
}
