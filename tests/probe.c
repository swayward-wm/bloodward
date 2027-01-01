/* Wayland client that checks what bloodward puts on the wire. Run by run-client.sh. */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <unistd.h>
#include <wayland-client.h>
#include "xdg-shell.h"

#define CHECK(c) do { if (!(c)) { fprintf(stderr, "probe: failed: %s\n", #c); exit(1); } } while (0)
#define LISTEN(p) wl_proxy_add_dispatcher((struct wl_proxy *)(p), on_event, NULL, NULL)

static struct wl_registry *reg;
static struct wl_compositor *comp;
static struct wl_shm *shm;
static struct xdg_wm_base *wm;
static int formats, done, late;

/* One dispatcher for every object: wl_registry, wl_shm, wl_callback and wl_output. */
static int on_event(const void *impl, void *proxy, uint32_t op, const struct wl_message *m, union wl_argument *a) {
	(void)impl, (void)proxy;
	if (!strcmp(m->name, "format")) formats++, late += done;
	else if (!strcmp(m->name, "done")) done |= op == 0; /* wl_output.done is 2 */
	else if (!strcmp(m->name, "name")) puts(a[0].s);
	if (strcmp(m->name, "global")) return 0;
	const char *i = a[1].s;
	if (!strcmp(i, "wl_compositor")) comp = wl_registry_bind(reg, a[0].u, &wl_compositor_interface, 4);
	if (!strcmp(i, "xdg_wm_base")) wm = wl_registry_bind(reg, a[0].u, &xdg_wm_base_interface, 1);
	if (!strcmp(i, "wl_shm")) LISTEN(shm = wl_registry_bind(reg, a[0].u, &wl_shm_interface, 1));
	if (!strcmp(i, "wl_output")) LISTEN(wl_registry_bind(reg, a[0].u, &wl_output_interface, 4));
	return 0;
}

/* Raw reads: libwayland-client would report the error before an earlier sync `done`. */
static void expect_error(int fd, void *object, uint32_t code) {
	uint32_t m[4], id = wl_proxy_get_id(object);
	char rest[4096];
	ssize_t n;
	CHECK(recv(fd, m, sizeof(m), MSG_PEEK | MSG_WAITALL) == sizeof(m));
	fprintf(stderr, "probe: first message: object %u opcode %u, on %u code %u\n", m[0], m[1] & 0xffff, m[2], m[3]);
	CHECK(m[0] == 1 && (m[1] & 0xffff) == 0 && m[2] == id && m[3] == code);
	while ((n = recv(fd, rest, sizeof(rest), 0)) > 0) {}
	CHECK(n == 0); /* EOF: the server hung up on a silent client */
}

int main(int argc, char **argv) {
	const char *m = argc > 1 ? argv[1] : "";
	struct wl_display *d = wl_display_connect(NULL);
	CHECK(d);
	int fd = wl_display_get_fd(d);
	alarm(5); /* a server that never answers or never hangs up is a failure */
	LISTEN(reg = wl_display_get_registry(d));
	CHECK(wl_display_roundtrip(d) >= 0);
	if (!strcmp(m, "order")) { /* the bind is still unsent: it and this sync go in one write */
		CHECK(shm);
		LISTEN(wl_display_sync(d));
		while (!done) CHECK(wl_display_dispatch(d) >= 0);
		CHECK(wl_display_roundtrip(d) >= 0 && formats >= 2 && !late);
		return 0;
	}
	CHECK(wl_display_roundtrip(d) >= 0);
	if (!strcmp(m, "outputs")) return 0; /* on_event printed the names */
	if (!strcmp(m, "shut-rd")) {
		CHECK(shutdown(fd, SHUT_RD) == 0);
		wl_display_sync(d);
		CHECK(wl_display_flush(d) > 0);
		/* Still connected, so only the server's own flush can log EV_CLIENT_GONE (kind 5). */
		return system("for _ in $(seq 100); do grep -q 'ev kind=5 ' \"$BW_LOG\" && exit; sleep 0.02; done; exit 1") != 0;
	}
	CHECK(comp && wm);
	struct wl_surface *s = wl_compositor_create_surface(comp);
	struct xdg_surface *x = xdg_wm_base_get_xdg_surface(wm, s);
	struct xdg_toplevel *t = xdg_surface_get_toplevel(x);
	if (!strcmp(m, "malformed")) {
		xdg_toplevel_set_title(t, "\xff");
		wl_display_sync(d);
		CHECK(wl_display_flush(d) > 0);
		expect_error(fd, t, 1);
	} else if (!strcmp(m, "bad-request")) {
		int mem = memfd_create("probe", MFD_CLOEXEC);
		CHECK(shm && mem >= 0 && ftruncate(mem, 1024) == 0);
		struct wl_shm_pool *p = wl_shm_create_pool(shm, mem, 1024);
		wl_surface_attach(s, wl_shm_pool_create_buffer(p, 0, 16, 16, 64, WL_SHM_FORMAT_ARGB8888), 0, 0);
		wl_surface_commit(s);
		CHECK(wl_display_flush(d) > 0);
		expect_error(fd, x, XDG_SURFACE_ERROR_UNCONFIGURED_BUFFER);
	} else CHECK(!"known mode");
	return 0;
}
