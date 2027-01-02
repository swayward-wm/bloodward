/* bloodward C shim: native ABI adapters only. No protocol or WM policy.
 * Single display, single thread. Hard cap: 400 lines. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <wayland-server.h> /* not -core.h: public struct wl_resource layout */
#include <gbm.h>
#include <GLES2/gl2.h>
#include <libinput.h>
#include <libseat.h>
#include <xf86drm.h>
#include <xcb/xcb.h>
#include <xcb/xfixes.h>

enum { EV_REQUEST, EV_BIND, EV_SYNC, EV_GONE, EV_CLIENT, EV_CLIENT_GONE,
       EV_SEAT_ENABLE, EV_SEAT_DISABLE, EV_DRM_FLIP };
enum { MAX_ARGS = 20, MAX_BYTES = 4096 };
#define NIL UINT64_MAX /* null string/array slot */
_Static_assert(UINTPTR_MAX == UINT64_MAX, "resource handles require 64-bit user data");

/* Blood @c_fn: append one record to the std.hot queue `q`. Nothing else. */
extern void bw_on_event(uint64_t q, uint32_t kind, uint32_t iface, uint32_t op,
	uint64_t client, uint64_t target, const uint64_t *args, size_t nargs,
	const uint8_t *bytes, size_t nbytes);

static struct {
	struct wl_display *display;
	struct wl_client *xwayland;
	struct wl_event_loop *loop;
	struct wl_listener client_created;
	struct wl_list globals;
	uint64_t queue;
	struct wl_interface *ifaces;
	uint32_t n_ifaces;
} bw;

/* ---- generational handles: a stale handle is NULL, never a dangling pointer */
struct slot { struct wl_resource *r; uint32_t gen, next; };
static struct slot *slots;
static uint32_t n_slots, free_slot; /* index 0 reserved: handle 0 == null */

static struct wl_resource *res_get(uint64_t h) {
	uint32_t i = (uint32_t)h;
	return i && i < n_slots && slots[i].gen == (uint32_t)(h >> 32) ? slots[i].r : NULL;
}
static uint64_t res_handle(struct wl_resource *r) {
	return r && r->object.implementation == &bw ? (uintptr_t)wl_resource_get_user_data(r) : 0;
}

/* `r` names the interface index for Blood's decoder; NULL for client events */
static void emit(uint32_t kind, struct wl_resource *r, uint32_t op, struct wl_client *c,
		const uint64_t *args, size_t n, const uint8_t *bytes, size_t nb) {
	uint32_t iface = UINT32_MAX; /* library-owned interface: wl_callback from sync */
	if (r) {
		uintptr_t at = (uintptr_t)wl_resource_get_interface(r), base = (uintptr_t)bw.ifaces;
		if (at >= base && at < base + bw.n_ifaces * sizeof(*bw.ifaces))
			iface = (uint32_t)((at - base) / sizeof(*bw.ifaces));
	}
	bw_on_event(bw.queue, kind, iface, op, (uintptr_t)c, res_handle(r), args, n, bytes, nb);
}
static void on_res_destroy(struct wl_resource *r) {
	uint64_t h = res_handle(r);
	struct slot *s = &slots[(uint32_t)h];
	s->r = NULL;
	if (++s->gen) { /* retire the slot rather than resurrect an old handle */
		s->next = free_slot;
		free_slot = (uint32_t)h;
	}
	emit(EV_GONE, r, 0, wl_resource_get_client(r), NULL, 0, NULL, 0);
}
static int dispatch(const void *impl, void *target, uint32_t op,
	const struct wl_message *msg, union wl_argument *a);
static uint64_t res_new(struct wl_client *c, const struct wl_interface *iface,
		int version, uint32_t id) {
	if (!free_slot) {
		uint32_t old = n_slots, cap = old ? old * 2 : 256;
		if (cap <= old) return 0;
		struct slot *grown = realloc(slots, cap * sizeof(*slots));
		if (!grown) return 0;
		slots = grown;
		for (uint32_t i = cap; i-- > (old ? old : 1);) {
			slots[i] = (struct slot){ .gen = 1, .next = free_slot };
			free_slot = i;
		}
		n_slots = cap;
	}
	if (version > iface->version) version = iface->version;
	struct wl_resource *r = wl_resource_create(c, iface, version, id);
	if (!r) return 0;
	uint32_t i = free_slot;
	free_slot = slots[i].next;
	slots[i].r = r;
	uint64_t h = (uint64_t)slots[i].gen << 32 | i;
	wl_resource_set_dispatcher(r, dispatch, &bw, (void *)(uintptr_t)h, on_res_destroy);
	return h;
}

/* ref: wayland/src/connection.c:wl_closure_dispatch -- even rejection owns fds. */
static void close_args_fds(const char *sig, const union wl_argument *a) {
	for (; *sig; sig++) {
		if (!strchr("iufhosna", *sig)) continue; /* since-version digits and '?' */
		if (*sig == 'h') close(a->h);
		a++;
	}
}

/* ---- request -> queue. new_id resources MUST exist before we return: the next
 * message in the same socket read may already target them. */
static int dispatch(const void *impl, void *target, uint32_t op,
		const struct wl_message *msg, union wl_argument *a) {
	(void)impl;
	struct wl_resource *r = target;
	struct wl_client *c = wl_resource_get_client(r);
	uint64_t slot[MAX_ARGS];
	uint8_t bytes[MAX_BYTES];
	size_t n = 0, nb = 0; /* libwayland rejects >20 arguments before dispatch */
	for (const char *s = msg->signature; *s; s++) {
		const void *data = NULL;
		size_t len = 0;
		switch (*s) {
		case 'i': slot[n] = (uint64_t)(int64_t)a[n].i; break;
		case 'u': slot[n] = a[n].u; break;
		case 'f': slot[n] = (uint64_t)(int64_t)a[n].f; break;
		case 'h': slot[n] = (uint64_t)(int64_t)a[n].h; break; /* ownership moves */
		case 'o': slot[n] = res_handle((struct wl_resource *)a[n].o); break;
		case 'n':
			if (!a[n].n || !msg->types || !msg->types[n]) goto invalid;
			slot[n] = res_new(c, msg->types[n], wl_resource_get_version(r), a[n].n);
			if (!slot[n]) {
				close_args_fds(msg->signature, a);
				wl_client_post_no_memory(c);
				return 0;
			}
			break;
		case 's':
			data = a[n].s;
			len = data ? strlen(a[n].s) : 0;
			break;
		case 'a':
			data = a[n].a ? a[n].a->data : NULL;
			len = a[n].a ? a[n].a->size : 0;
			if (a[n].a && !data) data = "";
			break;
		default: continue; /* since-version digits and '?' */
		}
		if (*s == 's' || *s == 'a') {
			if (len > MAX_BYTES - nb) goto invalid;
			slot[n] = data ? (uint64_t)nb << 32 | len : NIL;
			if (len) memcpy(bytes + nb, data, len);
			nb += len;
		}
		n++;
	}
	emit(EV_REQUEST, r, op, c, slot, n, bytes, nb);
	return 0;
invalid:
	close_args_fds(msg->signature, a);
	wl_client_post_implementation_error(c, "cannot enqueue request arguments");
	return 0;
}

struct global { struct wl_list link; struct wl_global *g; uint32_t iface; uint64_t token; int removed; };
static void on_bind(struct wl_client *c, void *data, uint32_t version, uint32_t id) {
	const struct global *g = data;
	uint64_t h = res_new(c, &bw.ifaces[g->iface], (int)version, id);
	if (!h) {
		wl_client_post_no_memory(c);
		return;
	}
	uint64_t args[2] = { g->token, version };
	emit(EV_BIND, res_get(h), 0, c, args, 2, NULL, 0);
}

/* Queue sync so done cannot overtake Blood events.
 * ref: wayland/src/wayland-server.c:display_interface */
static struct wl_display_interface display_impl;
static void on_sync(struct wl_client *c, struct wl_resource *r, uint32_t id) {
	(void)r;
	uint64_t h = res_new(c, &wl_callback_interface, 1, id);
	if (h) emit(EV_SYNC, res_get(h), 0, c, NULL, 0, NULL, 0);
	else wl_client_post_no_memory(c);
}
static void on_client_gone(struct wl_listener *l, void *data) {
	if (data == bw.xwayland) bw.xwayland = NULL;
	emit(EV_CLIENT_GONE, NULL, 0, data, NULL, 0, NULL, 0);
	free(l);
}
static void on_client(struct wl_listener *l, void *data) {
	(void)l;
	struct wl_client *c = data;
	struct wl_resource *d = wl_client_get_object(c, 1);
	const struct wl_display_interface *orig = d->object.implementation;
	display_impl.sync = on_sync;
	display_impl.get_registry = orig->get_registry;
	wl_resource_set_implementation(d, &display_impl, d->data, d->destroy);
	struct wl_listener *gone = calloc(1, sizeof(*gone));
	if (!gone) {
		wl_client_post_no_memory(c);
		return;
	}
	gone->notify = on_client_gone;
	wl_client_add_destroy_late_listener(c, gone);
	emit(EV_CLIENT, NULL, 0, c, NULL, 0, NULL, 0);
}

static bool global_visible(const struct wl_client *client, const struct wl_global *global, void *data) {
	(void)data;
	return strcmp(wl_global_get_interface(global)->name, "xwayland_shell_v1") || client == bw.xwayland;
}
int32_t bw_open(uint64_t queue) {
	if (bw.display) return -1;
	bw.queue = queue;
	wl_list_init(&bw.globals);
	bw.display = wl_display_create();
	if (!bw.display) return -1;
	wl_display_set_global_filter(bw.display, global_visible, NULL);
	bw.loop = wl_display_get_event_loop(bw.display);
	bw.client_created.notify = on_client;
	wl_display_add_client_created_listener(bw.display, &bw.client_created);
	return wl_event_loop_get_fd(bw.loop);
}

/* ref: sway/sway/server.c:server_init -- wayland-1..32, never wayland-0 */
int32_t bw_socket(void) {
	char name[16];
	for (int i = 1; i <= 32; i++) {
		snprintf(name, sizeof(name), "wayland-%d", i);
		if (wl_display_add_socket(bw.display, name) == 0) return i;
	}
	return -1;
}
/* wl_client_create takes ownership of fd on success. */
uint64_t bw_xwayland_client(int32_t fd) { return (uintptr_t)(bw.xwayland = wl_client_create(bw.display, fd)); }
void bw_xwayland_drop(void) { if (bw.xwayland) wl_client_destroy(bw.xwayland); }
uint32_t bw_resource_id(uint64_t h) { struct wl_resource *r = res_get(h); return r ? wl_resource_get_id(r) : 0; }
uint32_t bw_xcb_root(const xcb_setup_t *setup) { xcb_screen_iterator_t s = xcb_setup_roots_iterator(setup); return s.rem ? s.data->root : 0; }
uint32_t bw_xcb_atom(xcb_intern_atom_reply_t *reply) { uint32_t atom = reply->atom; free(reply); return atom; }
uint8_t bw_xcb_xfixes_present(xcb_connection_t *c) { const xcb_query_extension_reply_t *r = xcb_get_extension_data(c, &xcb_xfixes_id); return r && r->present; }
uint32_t bw_xcb_xfixes_major(xcb_xfixes_query_version_reply_t *r) { uint32_t major = r->major_version; free(r); return major; }
int32_t bw_dispatch(void) { return wl_event_loop_dispatch(bw.loop, 0); }
void bw_flush(void) { wl_display_flush_clients(bw.display); }
uint32_t bw_serial(void) { return wl_display_next_serial(bw.display); }
void bw_close(void) {
	struct global *g, *tmp;
	if (!bw.display) return;
	wl_display_destroy_clients(bw.display);
	wl_list_for_each_safe(g, tmp, &bw.globals, link) {
		wl_global_destroy(g->g);
		wl_list_remove(&g->link);
		free(g);
	}
	wl_display_destroy(bw.display);
	bw.display = NULL;
}

/* `token` comes back in EV_BIND args[0]; 0 on failure, 1 on success */
int32_t bw_global(uint32_t iface, int32_t version, uint64_t token) {
	struct global *g = iface < bw.n_ifaces ? calloc(1, sizeof(*g)) : NULL;
	if (!g) return 0;
	g->iface = iface;
	g->token = token;
	g->g = wl_global_create(bw.display, &bw.ifaces[iface], version, g, on_bind);
	if (!g->g) {
		free(g);
		return 0;
	}
	wl_list_insert(&bw.globals, &g->link);
	return 1;
}

/* Withdraws the advertisement only. The record stays until bw_close because a
 * client may already have a bind in flight. */
void bw_global_remove(uint64_t token) {
	struct global *g;
	wl_list_for_each(g, &bw.globals, link) {
		if (g->token == token && !g->removed) {
			g->removed = 1;
			wl_global_remove(g->g);
		}
	}
}

/* ---- queue -> client */
int32_t bw_post(uint64_t h, uint32_t op, const uint64_t *slot, size_t n,
		const uint8_t *bytes, size_t nb) {
	struct wl_resource *r = res_get(h);
	if (!r) return 0;
	const struct wl_interface *iface = wl_resource_get_interface(r);
	if (op >= (uint32_t)iface->event_count) return -1;
	const char *sig = iface->events[op].signature;
	int since = atoi(sig); /* no leading digits -> 0 */
	if (since > wl_resource_get_version(r)) return 0;
	union wl_argument a[MAX_ARGS];
	struct wl_array arr[MAX_ARGS];
	size_t k = 0;
	for (; *sig; sig++) {
		if (!strchr("iufhosna", *sig)) continue;
		if (k >= n || k >= MAX_ARGS) return -1;
		uint64_t v = slot[k], off = v >> 32, len = (uint32_t)v;
		if ((*sig == 's' || *sig == 'a') && v != NIL && off + len > nb) return -1;
		switch (*sig) {
		case 'o': case 'n':
			a[k].o = (struct wl_object *)res_get(v);
			if (v && !a[k].o) return 0; /* argument died: drop the event */
			if (a[k].o && wl_resource_get_client((struct wl_resource *)a[k].o) !=
			    wl_resource_get_client(r)) return -1;
			break;
		case 's':
			if (v != NIL && (off + len >= nb || bytes[off + len])) return -1;
			a[k].s = v == NIL ? NULL : (const char *)bytes + off;
			break;
		case 'a':
			if (v == NIL) return -1; /* libwayland only marshals non-null arrays */
			arr[k] = (struct wl_array){ .size = len, .data = len ? (void *)(bytes + off) : NULL };
			a[k].a = &arr[k];
			break;
		default: a[k].u = (uint32_t)v; break;
		}
		k++;
	}
	if (k != n) return -1;
	wl_resource_post_event_array(r, op, a);
	return 1;
}

/* Called while draining, never inside dispatch, so libwayland will not notice the
 * error until the client speaks again: flush it and hang up ourselves. */
void bw_error(uint64_t h, uint32_t code, const char *msg) {
	struct wl_resource *r = res_get(h);
	if (!r) return;
	struct wl_client *c = wl_resource_get_client(r);
	wl_resource_post_error(r, code, "%s", msg);
	wl_client_flush(c);
	wl_client_destroy(c);
}
void bw_destroy(uint64_t h) {
	struct wl_resource *r = res_get(h);
	if (r) wl_resource_destroy(r);
}

/* Server-created object on the client and version of `like`. */
uint64_t bw_create(uint64_t like, uint32_t iface) {
	struct wl_resource *r = res_get(like);
	return (r && iface < bw.n_ifaces) ? res_new(wl_resource_get_client(r), &bw.ifaces[iface], wl_resource_get_version(r), 0) : 0;
}
int32_t bw_version(uint64_t h) { struct wl_resource *r = res_get(h); return r ? wl_resource_get_version(r) : 0; }

/* ---- wl_interface tables, filled once by wlgen output; never freed */
int32_t bw_proto(uint32_t n) {
	if (bw.ifaces || !n) return -1;
	bw.ifaces = calloc(n, sizeof(*bw.ifaces));
	bw.n_ifaces = bw.ifaces ? n : 0;
	return bw.ifaces ? 0 : -1;
}
void bw_iface(uint32_t i, const char *name, int32_t version, int32_t requests, int32_t events) {
	struct wl_message *m = calloc((size_t)(requests + events) + 1, sizeof(*m));
	if (!m || i >= bw.n_ifaces) abort();
	bw.ifaces[i] = (struct wl_interface){ name, version, requests, m, events, m + requests };
}

/* m counts requests first, then events; types are interface indices, -1 = untyped */
void bw_msg(uint32_t i, uint32_t m, const char *name, const char *sig, const int32_t *types, size_t n) {
	const struct wl_interface **t = calloc(n + 1, sizeof(*t));
	if (!t || i >= bw.n_ifaces) abort();
	for (size_t k = 0; k < n; k++) if (types[k] >= 0) t[k] = &bw.ifaces[types[k]];
	((struct wl_message *)bw.ifaces[i].methods)[m] = (struct wl_message){ name, sig, t };
}

static void seat_enable(struct libseat *s, void *q) { bw_on_event((uintptr_t)q, EV_SEAT_ENABLE, 0, 0, 0, (uintptr_t)s, NULL, 0, NULL, 0); }
static void seat_disable(struct libseat *s, void *q) { bw_on_event((uintptr_t)q, EV_SEAT_DISABLE, 0, 0, 0, (uintptr_t)s, NULL, 0, NULL, 0); }
struct libseat *bw_seat_open(uint64_t queue) {
	static const struct libseat_seat_listener listener = { seat_enable, seat_disable };
	return libseat_open_seat(&listener, (void *)(uintptr_t)queue);
}

/* drmHandleEvent invokes its handlers synchronously on this thread. */
static _Thread_local uint64_t drm_queue;
static void drm_flip(int fd, unsigned seq, unsigned sec, unsigned usec, unsigned crtc, void *cookie) {
	(void)fd; uint64_t args[] = { crtc, sec, usec, seq };
	bw_on_event(drm_queue, EV_DRM_FLIP, 0, 0, 0, (uintptr_t)cookie, args, 4, NULL, 0);
}
int bw_drm_dispatch(int fd, uint64_t queue) {
	drmEventContext ctx = { .version = 3, .page_flip_handler2 = drm_flip };
	drm_queue = queue; return drmHandleEvent(fd, &ctx);
}

extern int bw_on_input_open(const char *path, int flags, uint64_t cookie);
extern void bw_on_input_close(int fd, uint64_t cookie);
static int input_open(const char *path, int flags, void *data) { return bw_on_input_open(path, flags, (uintptr_t)data); }
static void input_close(int fd, void *data) { bw_on_input_close(fd, (uintptr_t)data); }
struct libinput *bw_input_create(struct udev *udev, uint64_t cookie) {
	static const struct libinput_interface iface = { input_open, input_close };
	return libinput_udev_create_context(&iface, (void *)(uintptr_t)cookie, udev);
}
uint32_t bw_gbm_handle(struct gbm_bo *bo, int plane) { return gbm_bo_get_handle_for_plane(bo, plane).u32; }
void bw_gl_shader_source(GLuint shader, const char *source) { glShaderSource(shader, 1, &source, NULL); }
