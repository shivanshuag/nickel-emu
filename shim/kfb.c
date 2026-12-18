/*
 * kfb: a freestanding LD_PRELOAD shim that fakes an i.MX EPDC framebuffer (/dev/fb0) and an
 * evdev touchscreen for an ARM (armhf) userland running under qemu-user.
 *
 * SPDX-License-Identifier: MIT
 *
 * How: /dev/fb0 inside the container is a bind-mounted plain file (so open/access/mmap work
 * natively, and the host can read the pixels). This shim exports `ioctl`, which interposes on
 * libc's `ioctl@GLIBC_2.4` for every library that calls it through the PLT. A request whose
 * type byte is 'F' (fbdev and MXCFB ioctls) on a descriptor that is a regular file is answered
 * here; 'E' (evdev) requests on a FIFO are answered as a multi-touch panel; everything else
 * goes to the kernel with a raw syscall.
 *
 * Imports __errno_location, getenv, environ and dlsym (GLIBC_2.4). dlsym(RTLD_NEXT) is used by
 * the Qt logging hook. shim/build.sh builds it with zig; see the flags there.
 *
 * Env: KFB_PANEL=WxH (native panel, default 1448x1072, landscape like EPDC panels),
 *      KFB_MM=WxH (physical size in mm, portrait, default 91x123: about 6 inches),
 *      KFB_BPP (initial depth, default 32), KFB_ROTATE (initial rotate, default 3),
 *      KFB_GEOM (path of a text file the shim rewrites with the current geometry),
 *      KFB_LOG=1 (log every 'F' ioctl to stderr), KFB_UPDATES (path: append one line per
 *      MXCFB_SEND_UPDATE), KFB_TOUCH (touch FIFO path, default /dev/input/event1),
 *      KFB_TOUCH_XMIN / XMAX / YMIN / YMAX (ABS ranges of the panel; minima may be negative),
 *      KFB_TOUCH_NAME, KFB_EXEC (see execve below),
 *      KFB_QTLOG=1 (keep Qt's default logging filter).
 */
typedef unsigned int u32;
typedef unsigned short u16;
typedef unsigned long ulong;

extern int *__errno_location(void);
extern char *getenv(const char *);

/* ---- raw syscalls (ARM EABI: number in r7, svc 0) ---- */
static long sys3(long n, long a, long b, long c) {
	register long r0 __asm__("r0") = a;
	register long r1 __asm__("r1") = b;
	register long r2 __asm__("r2") = c;
	register long r7 __asm__("r7") = n;
	__asm__ volatile("svc 0" : "+r"(r0) : "r"(r1), "r"(r2), "r"(r7) : "memory");
	return r0;
}
#define NR_write 4
#define NR_open 5
#define NR_close 6
#define NR_ioctl 54
#define NR_fstat64 197

struct fb_bitfield { u32 offset, length, msb_right; };
struct fb_var_screeninfo {
	u32 xres, yres, xres_virtual, yres_virtual, xoffset, yoffset, bits_per_pixel, grayscale;
	struct fb_bitfield red, green, blue, transp;
	u32 nonstd, activate, height, width, accel_flags, pixclock, left_margin, right_margin,
		upper_margin, lower_margin, hsync_len, vsync_len, sync, vmode, rotate, colorspace,
		reserved[4];
};
struct fb_fix_screeninfo {
	char id[16];
	ulong smem_start;
	u32 smem_len, type, type_aux, visual;
	u16 xpanstep, ypanstep, ywrapstep;
	u32 line_length;
	ulong mmio_start;
	u32 mmio_len, accel;
	u16 capabilities, reserved[2];
};
_Static_assert(sizeof(struct fb_var_screeninfo) == 160, "var");
_Static_assert(sizeof(struct fb_fix_screeninfo) == 68, "fix");

static struct fb_var_screeninfo var;
static struct fb_fix_screeninfo fix;
static u32 panel_w = 1448, panel_h = 1072;
static u32 mm_w = 91, mm_h = 123;
static int inited, logon;
static u32 nupdates;

static void *mset(void *d, int c, u32 n) { volatile unsigned char *p = d; while (n--) *p++ = (unsigned char)c; return d; }
static void *mcpy(void *d, const void *s, u32 n) { volatile unsigned char *p = d; const unsigned char *q = s; while (n--) *p++ = *q++; return d; }
/* the compiler may emit calls to these; keep them local */
void *memset(void *d, int c, unsigned n) __attribute__((visibility("hidden")));
void *memset(void *d, int c, unsigned n) { return mset(d, c, n); }
void *memcpy(void *d, const void *s, unsigned n) __attribute__((visibility("hidden")));
void *memcpy(void *d, const void *s, unsigned n) { return mcpy(d, s, n); }

static u32 slen(const char *s) { u32 n = 0; while (s[n]) n++; return n; }
static u32 atou(const char *s, const char **end) {
	u32 v = 0; while (*s >= '0' && *s <= '9') v = v * 10 + (u32)(*s++ - '0');
	if (end) *end = s; return v;
}
/* tiny formatter: appends decimal / hex / strings to a buffer */
struct buf { char b[512]; u32 n; };
static void bs(struct buf *b, const char *s) { while (*s && b->n < sizeof b->b - 1) b->b[b->n++] = *s++; }
static void bu(struct buf *b, u32 v) { char t[12]; int i = 0; do t[i++] = (char)('0' + v % 10); while (v /= 10); while (i && b->n < sizeof b->b - 1) b->b[b->n++] = t[--i]; }
static void bx(struct buf *b, u32 v) { bs(b, "0x"); for (int i = 28; i >= 0; i -= 4) { u32 d = (v >> i) & 15; char c = (char)(d < 10 ? '0' + d : 'a' + d - 10); if (b->n < sizeof b->b - 1) b->b[b->n++] = c; } }
static void blog(struct buf *b) { if (logon) sys3(NR_write, 2, (long)b->b, b->n); }

static void layout(void) {
	/* what mxc_epdc_fb does on set_par: odd rotations swap the panel's axes; the virtual width
	 * is aligned to 32 pixels; two screens' worth of virtual height. */
	if (var.rotate & 1) { var.xres = panel_h; var.yres = panel_w; }
	else { var.xres = panel_w; var.yres = panel_h; }
	var.xres_virtual = (var.xres + 31) & ~31u;
	var.yres_virtual = var.yres * 2;
	if (var.bits_per_pixel != 8 && var.bits_per_pixel != 16 && var.bits_per_pixel != 32)
		var.bits_per_pixel = 32;
	struct fb_bitfield z = {0, 0, 0};
	var.transp = z;
	if (var.bits_per_pixel == 32) {
		var.grayscale = 0;
		var.red = (struct fb_bitfield){16, 8, 0};
		var.green = (struct fb_bitfield){8, 8, 0};
		var.blue = (struct fb_bitfield){0, 8, 0};
		var.transp = (struct fb_bitfield){24, 8, 0};
	} else if (var.bits_per_pixel == 16) {
		var.grayscale = 0;
		var.red = (struct fb_bitfield){11, 5, 0};
		var.green = (struct fb_bitfield){5, 6, 0};
		var.blue = (struct fb_bitfield){0, 5, 0};
	} else {
		if (!var.grayscale) var.grayscale = 1;
		var.red = var.green = var.blue = (struct fb_bitfield){0, 8, 0};
	}
	var.height = mm_h; var.width = mm_w; /* mm, KFB_MM */
	fix.line_length = var.xres_virtual * var.bits_per_pixel / 8;
	fix.smem_len = fix.line_length * var.yres_virtual;
	fix.visual = var.bits_per_pixel == 8 ? 1 /* STATIC_PSEUDOCOLOR */ : 2 /* TRUECOLOR */;
}

static void write_geom(void) {
	const char *p = getenv("KFB_GEOM");
	if (!p) return;
	struct buf b = {.n = 0};
	bs(&b, "xres="); bu(&b, var.xres); bs(&b, " yres="); bu(&b, var.yres);
	bs(&b, " xres_virtual="); bu(&b, var.xres_virtual); bs(&b, " yres_virtual="); bu(&b, var.yres_virtual);
	bs(&b, " xoffset="); bu(&b, var.xoffset); bs(&b, " yoffset="); bu(&b, var.yoffset);
	bs(&b, " bpp="); bu(&b, var.bits_per_pixel); bs(&b, " grayscale="); bu(&b, var.grayscale);
	bs(&b, " rotate="); bu(&b, var.rotate); bs(&b, " line_length="); bu(&b, fix.line_length);
	bs(&b, " updates="); bu(&b, nupdates); bs(&b, "\n");
	long fd = sys3(NR_open, (long)p, 01 | 0100 | 01000 /* WRONLY|CREAT|TRUNC */, 0644);
	if (fd < 0) return;
	sys3(NR_write, fd, (long)b.b, b.n);
	sys3(NR_close, fd, 0, 0);
}

static void init(void) {
	if (inited) return;
	inited = 1;
	const char *e;
	if ((e = getenv("KFB_LOG")) && *e == '1') logon = 1;
	if ((e = getenv("KFB_PANEL"))) { const char *x; panel_w = atou(e, &x); if (*x == 'x') panel_h = atou(x + 1, 0); }
	if ((e = getenv("KFB_MM"))) { const char *x; mm_w = atou(e, &x); if (*x == 'x') mm_h = atou(x + 1, 0); }
	var.bits_per_pixel = (e = getenv("KFB_BPP")) ? atou(e, 0) : 32;
	var.rotate = (e = getenv("KFB_ROTATE")) ? atou(e, 0) : 3;
	mcpy(fix.id, "mxc_epdc_fb", 12);
	fix.type = 0; /* PACKED_PIXELS */
	fix.ypanstep = 1;
	fix.smem_start = 0x80000000ul;
	layout();
	write_geom();
}

static u32 fd_type(int fd) {
	unsigned char st[104]; /* struct stat64 on ARM EABI */
	if (sys3(NR_fstat64, fd, (long)st, 0) < 0) return 0;
	u32 mode; mcpy(&mode, st + 16, 4);
	return mode & 0170000;
}
static int is_regular(int fd) { return fd_type(fd) == 0100000; }
static int is_fifo(int fd) { return fd_type(fd) == 0010000; }

/* ---- fake evdev touchscreen: a FIFO at KFB_TOUCH (default /dev/input/event1) ----
 * The touch plugin opens it with open(); we reopen it O_RDWR so the reader also holds a write
 * end and never sees EOF between host writes. open64() of the same path fails with ENOENT: the
 * keyboard plugin uses open64 and would otherwise steal events from the FIFO. 'E' ioctls on a
 * FIFO describe a multitouch type-B panel (slots, tracking id, position, pressure, BTN_TOUCH). */
static int streq(const char *a, const char *b) { while (*a && *a == *b) a++, b++; return *a == *b; }
static const char *touch_path(void) { const char *p = getenv("KFB_TOUCH"); return p ? p : "/dev/input/event1"; }
static u32 envu(const char *k, u32 d) { const char *e = getenv(k); return e ? atou(e, 0) : d; }
static u32 envi(const char *k, int d) { /* signed, returned as the s32 bit pattern */
	const char *e = getenv(k); if (!e) return (u32)d;
	if (*e == '-') return (u32)-(int)atou(e + 1, 0);
	return atou(e, 0);
}
static void setbit(unsigned char *b, u32 n, u32 bit) { if (bit / 8 < n) b[bit / 8] |= (unsigned char)(1u << (bit % 8)); }

static long sys_open(const char *path, int flags, int mode) { return sys3(NR_open, (long)path, flags, mode); }
static int ret_errno(long r) { if ((unsigned long)r > -4096UL) { *__errno_location() = (int)-r; return -1; } return (int)r; }

int open(const char *path, int flags, int mode) {
	if (path && streq(path, touch_path())) {
		flags = (flags & ~3) | 2; /* O_RDWR */
		long r = sys_open(path, flags, mode);
		struct buf b = {.n = 0}; bs(&b, "[kfb] touch open fd="); bu(&b, (u32)r); bs(&b, "\n");
		init(); blog(&b);
		return ret_errno(r);
	}
	return ret_errno(sys_open(path, flags, mode));
}
int open64(const char *path, int flags, int mode) {
	if (path && streq(path, touch_path())) { *__errno_location() = 2; return -1; }
	return ret_errno(sys_open(path, flags | 0400000 /* O_LARGEFILE on ARM */, mode));
}

static int evdev_ioctl(int fd, ulong req, void *arg) {
	u32 nr = req & 0xff, size = (req >> 16) & 0x3fff;
	struct buf b = {.n = 0};
	bs(&b, "[kfb] evdev fd="); bu(&b, (u32)fd); bs(&b, " req="); bx(&b, (u32)req); bs(&b, "\n"); blog(&b);
	if (nr >= 0x20 && nr < 0x40) { /* EVIOCGBIT(type, size) */
		unsigned char *bits = arg; mset(bits, 0, size);
		u32 type = nr - 0x20;
		if (type == 0) { setbit(bits, size, 0); setbit(bits, size, 1); setbit(bits, size, 3); }
		if (type == 1) setbit(bits, size, 0x14a); /* BTN_TOUCH */
		if (type == 3) { setbit(bits, size, 0x2f); setbit(bits, size, 0x30); setbit(bits, size, 0x35);
			setbit(bits, size, 0x36); setbit(bits, size, 0x39); setbit(bits, size, 0x3a); }
		return (int)size;
	}
	if (nr >= 0x40 && nr < 0x80) { /* EVIOCGABS(code): value, min, max, fuzz, flat, resolution */
		u32 code = nr - 0x40, *a = arg; mset(a, 0, 24);
		/* The plugin maps without scaling (Clara HD: device (x, y) to screen (1080 - y, x)), so
		 * the maxima must cover the screen's sides; emu.sh sets them per model. */
		if (code == 0x35 || code == 0x00) { a[1] = envi("KFB_TOUCH_XMIN", 0); a[2] = envu("KFB_TOUCH_XMAX", 1447); return 0; }
		if (code == 0x36 || code == 0x01) { a[1] = envi("KFB_TOUCH_YMIN", 0); a[2] = envu("KFB_TOUCH_YMAX", 1080); return 0; }
		if (code == 0x3a || code == 0x18) { a[2] = 255; return 0; }
		if (code == 0x2f) { a[2] = 9; return 0; }
		if (code == 0x30) { a[2] = 255; return 0; }
		if (code == 0x39) { a[2] = 65535; return 0; }
		*__errno_location() = 22; return -1; /* not supported: EINVAL */
	}
	if (nr == 0x06) { /* EVIOCGNAME(len) */
		const char *n = getenv("KFB_TOUCH_NAME"); if (!n) n = "cyttsp5_mt";
		u32 l = slen(n) + 1; if (l > size) l = size; mcpy(arg, n, l); return (int)l;
	}
	if (nr == 0x01) { *(u32 *)arg = 0x010001; return 0; } /* EVIOCGVERSION */
	if (nr == 0x90) return 0;                            /* EVIOCGRAB */
	if (((req >> 30) & 2) && arg && size) mset(arg, 0, size);
	return 0;
}

static void log_req(int fd, ulong req, const char *what) {
	struct buf b = {.n = 0};
	bs(&b, "[kfb] fd="); bu(&b, (u32)fd); bs(&b, " req="); bx(&b, (u32)req); bs(&b, " "); bs(&b, what);
	if (req == 0x4601 || req == 0x4600) {
		bs(&b, " -> "); bu(&b, var.xres); bs(&b, "x"); bu(&b, var.yres); bs(&b, "@"); bu(&b, var.bits_per_pixel);
		bs(&b, " rot="); bu(&b, var.rotate); bs(&b, " gray="); bu(&b, var.grayscale);
	}
	bs(&b, "\n");
	blog(&b);
}

static void note_update(const u32 *upd) {
	nupdates++;
	const char *p = getenv("KFB_UPDATES");
	/* struct mxcfb_update_data starts with the region: top, left, width, height; then
	 * waveform_mode, update_mode, update_marker, temp, flags */
	struct buf b = {.n = 0};
	bs(&b, "update "); bu(&b, nupdates); bs(&b, " top="); bu(&b, upd[0]); bs(&b, " left="); bu(&b, upd[1]);
	bs(&b, " w="); bu(&b, upd[2]); bs(&b, " h="); bu(&b, upd[3]); bs(&b, " wf="); bu(&b, upd[4]);
	bs(&b, " mode="); bu(&b, upd[5]); bs(&b, " marker="); bu(&b, upd[6]); bs(&b, " flags="); bu(&b, upd[8]); bs(&b, "\n");
	if (p) {
		long fd = sys3(NR_open, (long)p, 01 | 0100 | 02000 /* WRONLY|CREAT|APPEND */, 0644);
		if (fd >= 0) { sys3(NR_write, fd, (long)b.b, b.n); sys3(NR_close, fd, 0, 0); }
	}
	blog(&b);
	write_geom();
}

int ioctl(int fd, ulong req, void *arg) {
	if (((req >> 8) & 0xff) == 'F' && is_regular(fd)) {
		init();
		u32 nr = req & 0xff, dir = (req >> 30) & 3, size = (req >> 16) & 0x3fff;
		if (req == 0x4600) { mcpy(arg, &var, sizeof var); log_req(fd, req, "GET_VSCREENINFO"); return 0; }
		if (req == 0x4602) { mcpy(arg, &fix, sizeof fix); log_req(fd, req, "GET_FSCREENINFO"); return 0; }
		if (req == 0x4601) {
			const struct fb_var_screeninfo *v = arg;
			var.bits_per_pixel = v->bits_per_pixel;
			var.grayscale = v->grayscale;
			var.rotate = v->rotate & 3;
			var.xoffset = 0;
			var.yoffset = v->yoffset;
			var.activate = v->activate;
			layout();
			mcpy(arg, &var, sizeof var); /* the driver writes back what it chose */
			log_req(fd, req, "PUT_VSCREENINFO");
			write_geom();
			return 0;
		}
		if (req == 0x4606) { /* FBIOPAN_DISPLAY */
			const struct fb_var_screeninfo *v = arg;
			var.yoffset = v->yoffset; log_req(fd, req, "PAN"); write_geom(); return 0;
		}
		if (nr == 0x2e && dir == 1 && size >= 36) { note_update(arg); return 0; } /* MXCFB_SEND_UPDATE */
		/* everything else (MXCFB_WAIT_FOR_UPDATE_COMPLETE, SET_WAVEFORM_MODES, SET_TEMPERATURE,
		 * SET_AUTO_UPDATE_MODE, SET_UPDATE_SCHEME, PWRDOWN_DELAY, FBIOBLANK...) succeeds; a read
		 * direction gets zeros, except a wait-for-update, whose marker stays as given. */
		if ((dir & 2) && nr != 0x2f && arg && size) mset(arg, 0, size);
		log_req(fd, req, "other (no-op)");
		return 0;
	}
	if (((req >> 8) & 0xff) == 'E' && is_fifo(fd)) { init(); return evdev_ioctl(fd, req, arg); }
	return ret_errno(sys3(NR_ioctl, fd, (long)req, (long)arg));
}

/* ---- exec: run allowed ARM programs through the container's qemu-arm-static ----
 * qemu-user without binfmt cannot execve an ARM binary, so Nickel's helper processes fail
 * ("After execve: Permission denied"). For paths that start with one of the colon-separated
 * prefixes in KFB_EXEC (none by default), the hook re-execs as
 * /qemu-arm-static PATH ARGS, or /qemu-arm-static /bin/sh SCRIPT ARGS for "#!" scripts.
 * Everything else goes to the kernel unchanged and keeps failing, as before. */
#define NR_read 3
#define NR_execve 11
extern char **environ;
static int allowed(const char *path) {
	const char *a = getenv("KFB_EXEC");
	if (!a || !path) return 0;
	while (*a) {
		const char *p = path, *q = a;
		while (*q && *q != ':' && *p == *q) p++, q++;
		if (q != a && (!*q || *q == ':')) return 1;
		while (*a && *a != ':') a++;
		if (*a == ':') a++;
	}
	return 0;
}
static int is_script(const char *path) {
	char h[2] = {0, 0};
	long fd = sys3(NR_open, (long)path, 0, 0);
	if (fd < 0) return 0;
	sys3(NR_read, fd, (long)h, 2);
	sys3(NR_close, fd, 0, 0);
	return h[0] == '#' && h[1] == '!';
}
int execve(const char *path, char *const argv[], char *const envp[]) {
	if (allowed(path)) {
		const char *nv[64];
		int n = 0, i = 1;
		nv[n++] = "/qemu-arm-static";
		if (is_script(path)) nv[n++] = "/bin/sh";
		nv[n++] = path;
		while (argv && argv[0] && argv[i] && n < 63) nv[n++] = argv[i++];
		nv[n] = 0;
		init();
		struct buf b; b.n = 0; bs(&b, "[kfb] exec via qemu: "); bs(&b, path); bs(&b, "\n"); blog(&b);
		return ret_errno(sys3(NR_execve, (long)"/qemu-arm-static", (long)nv, (long)envp));
	}
	return ret_errno(sys3(NR_execve, (long)path, (long)argv, (long)envp));
}
int execv(const char *path, char *const argv[]) { return execve(path, argv, environ); }
int execvp(const char *file, char *const argv[]) {
	const char *p;
	for (p = file; *p; p++) if (*p == '/') return execve(file, argv, environ);
	const char *path = getenv("PATH");
	if (!path) path = "/bin:/usr/bin";
	char full[512];
	while (*path) {
		u32 n = 0;
		while (*path && *path != ':' && n < 400) full[n++] = *path++;
		if (*path == ':') path++;
		if (n) full[n++] = '/';
		for (p = file; *p && n < 510; p++) full[n++] = *p;
		full[n] = 0;
		execve(full, argv, environ);
	}
	return -1;
}

/* ---- Qt logging: the app installs its own category filter, which keeps debug output off. With
 * KFB_QTLOG=1 the install is skipped, so Qt's default filter (and QT_LOGGING_RULES) decides. */
typedef void (*qcat_filter)(void *);
extern void *dlsym(void *, const char *);
qcat_filter _ZN16QLoggingCategory13installFilterEPFvPS_E(qcat_filter f)
{
	const char *e = getenv("KFB_QTLOG");
	if (e && *e == '1') return 0;
	qcat_filter (*real)(qcat_filter) = (qcat_filter (*)(qcat_filter))
		dlsym((void *)-1L /* RTLD_NEXT */, "_ZN16QLoggingCategory13installFilterEPFvPS_E");
	return real ? real(f) : 0;
}
