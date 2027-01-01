#include <stdint.h>
#include <wayland-server.h>

static struct wl_display *display;

int32_t bw_open(uint64_t queue) {
	(void)queue;
	display = wl_display_create();
	return display ? wl_event_loop_get_fd(wl_display_get_event_loop(display)) : -1;
}

void bw_close(void) {
	wl_display_destroy(display);
	display = NULL;
}
