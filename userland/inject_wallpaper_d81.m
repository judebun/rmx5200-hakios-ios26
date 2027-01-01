/*
 * libhakios-wallpaper.dylib (D81 / iOS 26.6.2 23G90):
 * 1) Rasterizes static SwiftUI CAShapeLayer wallpaper stripes once into a CGImage texture
 *    (adapted from components/wallpaper/inject_wallpaper.m).
 * 2) Caps CollectionsPoster CADisplayLink / MTKView refresh rate to <= 10 fps (preferred 5 fps)
 *    so the background iOS 26 animated poster stops burning ~28% CPU nonstop while idle.
 */
#import <Foundation/Foundation.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/message.h>
#import <objc/runtime.h>
#include <fcntl.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include <sys/sysctl.h>
#include <unistd.h>

static void
say(NSString *text)
{
	static int fd = -2;
	if (fd == -2) fd = open("/dev/console", O_WRONLY | O_NOCTTY);
	NSData *d = [[text stringByAppendingString:@"\n"] dataUsingEncoding:NSUTF8StringEncoding];
	if (fd >= 0) write(fd, [d bytes], [d length]);
}

static unsigned
rasterize(CALayer *layer, unsigned depth)
{
	unsigned shapes = 0, made = 0;
	CGFloat scale = 0;

	if (layer == nil || depth > 24) return 0;
	for (CALayer *s in [layer sublayers]) {
		if ([s isKindOfClass:[CAShapeLayer class]]) shapes++, scale = MAX(scale, [s contentsScale]);
	}
	if (shapes >= 2 && ![layer shouldRasterize]) {
		[layer setRasterizationScale:scale > 0 ? scale : 2];
		[layer setShouldRasterize:YES];
		made++;
	}
	for (CALayer *s in [layer sublayers]) made += rasterize(s, depth + 1);
	return made;
}

static int
mode(void)
{
	static int m = -1;
	if (m < 0) {
		char args[1024] = "";
		size_t size = sizeof(args) - 1;
		const char *at;

		m = 2;
		if (sysctlbyname("kern.bootargs", args, &size, NULL, 0) == 0 && (at = strstr(args, "wallpaper_raster=")) != NULL) {
			m = atoi(at + strlen("wallpaper_raster="));
		}
	}
	return m;
}

static NSString *
shapesOf(CALayer *layer)
{
	const CGRect b = [layer bounds];
	NSMutableString *sig = [NSMutableString stringWithFormat:@"%.2f %.2f %.2f %.2f:", b.origin.x, b.origin.y, b.size.width, b.size.height];

	for (CALayer *l in [layer sublayers]) {
		if (![l isKindOfClass:[CAShapeLayer class]]) continue;
		CAShapeLayer *s = (CAShapeLayer *)l;
		CGRect box = [s path] != NULL ? CGPathGetBoundingBox([s path]) : CGRectNull;
		CGColorRef c = [s fillColor];
		const CGRect f = [s frame];
		[sig appendFormat:@"%.2f %.2f %.2f %.2f %.2f %.2f %.2f %.2f %.3f", box.origin.x, box.origin.y, box.size.width, box.size.height,
		     f.origin.x, f.origin.y, f.size.width, f.size.height, [s opacity]];
		for (size_t i = 0; c != NULL && i < CGColorGetNumberOfComponents(c); i++) [sig appendFormat:@" %.4f", CGColorGetComponents(c)[i]];
		[sig appendString:@";"];
	}
	return sig;
}

#define PICTURE_MAX (16.0 * 1024 * 1024)

static unsigned
picture(CALayer *layer, unsigned depth)
{
	static NSMapTable *drawn;
	unsigned shapes = 0, made = 0;
	CGFloat scale = 0;

	if (layer == nil || depth > 24) return 0;
	if (drawn == nil) drawn = [[NSMapTable weakToStrongObjectsMapTable] retain];
	for (CALayer *s in [layer sublayers]) {
		if ([s isKindOfClass:[CAShapeLayer class]]) shapes++, scale = MAX(scale, [s contentsScale]);
	}
	NSString *sig = shapes >= 2 ? shapesOf(layer) : nil;
	NSString *had = [drawn objectForKey:layer];
	if (sig == nil) {
		if (had != nil) {
			[CATransaction begin];
			[CATransaction setDisableActions:YES];
			[layer setContents:nil];
			for (CALayer *s in [layer sublayers]) {
				if ([s isKindOfClass:[CAShapeLayer class]]) [s setHidden:NO];
			}
			[CATransaction commit];
			[drawn removeObjectForKey:layer];
		}
	} else if ([sig isEqualToString:had]) {
		[CATransaction begin];
		[CATransaction setDisableActions:YES];
		for (CALayer *s in [layer sublayers]) {
			if ([s isKindOfClass:[CAShapeLayer class]] && ![s isHidden]) [s setHidden:YES];
		}
		[CATransaction commit];
	} else {
		const CGRect b = [layer bounds];
		const CGFloat k = scale > 0 ? scale : 2;
		const double fw = ceil(b.size.width * k), fh = ceil(b.size.height * k);
		const BOOL fits = isfinite(fw) && isfinite(fh) && fw > 0 && fh > 0 && fw * fh <= PICTURE_MAX;
		const size_t w = fits ? (size_t)fw : 0, h = fits ? (size_t)fh : 0;
		CGColorSpaceRef rgb = CGColorSpaceCreateDeviceRGB();
		CGContextRef cx = w && h ? CGBitmapContextCreate(NULL, w, h, 8, 0, rgb, kCGImageAlphaPremultipliedFirst | kCGBitmapByteOrder32Little) : NULL;

		CGColorSpaceRelease(rgb);
		if (cx != NULL) {
			[CATransaction begin];
			[CATransaction setDisableActions:YES];
			[layer setContents:nil];
			[layer setShouldRasterize:NO];
			for (CALayer *s in [layer sublayers]) {
				if ([s isKindOfClass:[CAShapeLayer class]]) [s setHidden:NO];
			}
			CGContextTranslateCTM(cx, 0, (CGFloat)h);
			CGContextScaleCTM(cx, k, -k);
			CGContextTranslateCTM(cx, -b.origin.x, -b.origin.y);
			[layer renderInContext:cx];
			CGImageRef image = CGBitmapContextCreateImage(cx);
			[layer setContents:(__bridge id)image];
			[layer setContentsScale:k];
			for (CALayer *s in [layer sublayers]) {
				if ([s isKindOfClass:[CAShapeLayer class]]) [s setHidden:YES];
			}
			[CATransaction commit];
			CGImageRelease(image);
			CGContextRelease(cx);
			[drawn setObject:shapesOf(layer) forKey:layer];
			made++;
			say([NSString stringWithFormat:@"hakios: wallpaper-d81: %u shape layers drawn into %zux%zu static texture", shapes, w, h]);
		}
	}
	for (CALayer *s in [layer sublayers]) made += picture(s, depth + 1);
	return made;
}

static void
look(void)
{
	Class window = NSClassFromString(@"UIWindow");
	SEL all = NSSelectorFromString(@"allWindowsIncludingInternalWindows:onlyVisibleWindows:");
	NSMutableArray *roots = [NSMutableArray array];

	if (window != Nil && [window respondsToSelector:all]) {
		for (id w in ((id (*)(id, SEL, BOOL, BOOL))objc_msgSend)(window, all, YES, NO)) {
			if ([w layer] != nil) [roots addObject:[w layer]];
		}
	}
	Class context = NSClassFromString(@"CAContext");
	SEL contexts = NSSelectorFromString(@"allContexts");
	if (context != Nil && [context respondsToSelector:contexts]) {
		for (id c in ((id (*)(id, SEL))objc_msgSend)(context, contexts)) {
			CALayer *l = [c respondsToSelector:@selector(layer)] ? ((CALayer * (*)(id, SEL))objc_msgSend)(c, @selector(layer)) : nil;
			if (l != nil && ![roots containsObject:l]) [roots addObject:l];
		}
	}
	for (CALayer *l in roots) {
		if (mode() == 2) picture(l, 0);
		else rasterize(l, 0);
	}
}

/* ---- D81: Throttle CollectionsPoster CADisplayLink / MTKView to stop 28% idle CPU burn ---- */
static void (*orig_dl_setFPS)(id, SEL, NSInteger);
static void (*orig_dl_setRange)(id, SEL, CAFrameRateRange);
static void (*orig_dl_add)(id, SEL, NSRunLoop *, NSRunLoopMode);
static void (*orig_mtk_setFPS)(id, SEL, NSInteger);

static CAFrameRateRange
clamped_range(CAFrameRateRange r)
{
	r.minimum = 1.0f;
	r.maximum = 1.0f;
	r.preferred = 1.0f;
	return r;
}

static void
my_dl_setFPS(id self, SEL _cmd, NSInteger fps)
{
	if (fps == 0 || fps > 1) fps = 1;
	if (orig_dl_setFPS) orig_dl_setFPS(self, _cmd, fps);
}

static void
my_dl_setRange(id self, SEL _cmd, CAFrameRateRange r)
{
	if (orig_dl_setRange) orig_dl_setRange(self, _cmd, clamped_range(r));
}

static void
my_dl_add(id self, SEL _cmd, NSRunLoop *rl, NSRunLoopMode m)
{
	if (orig_dl_setRange) {
		CAFrameRateRange r = { .minimum = 1.0f, .maximum = 1.0f, .preferred = 1.0f };
		orig_dl_setRange(self, @selector(setPreferredFrameRateRange:), r);
	} else if (orig_dl_setFPS) {
		orig_dl_setFPS(self, @selector(setPreferredFramesPerSecond:), 1);
	}
	if (orig_dl_add) orig_dl_add(self, _cmd, rl, m);
}

static void
my_mtk_setFPS(id self, SEL _cmd, NSInteger fps)
{
	if (fps == 0 || fps > 1) fps = 1;
	if (orig_mtk_setFPS) orig_mtk_setFPS(self, _cmd, fps);
}

static void
install_fps_cap(void)
{
	Class dl = objc_getClass("CADisplayLink");
	if (dl) {
		Method m1 = class_getInstanceMethod(dl, @selector(setPreferredFramesPerSecond:));
		if (m1) orig_dl_setFPS = (void (*)(id, SEL, NSInteger))method_setImplementation(m1, (IMP)my_dl_setFPS);
		Method m2 = class_getInstanceMethod(dl, @selector(setPreferredFrameRateRange:));
		if (m2) orig_dl_setRange = (void (*)(id, SEL, CAFrameRateRange))method_setImplementation(m2, (IMP)my_dl_setRange);
		Method m3 = class_getInstanceMethod(dl, @selector(addToRunLoop:forMode:));
		if (m3) orig_dl_add = (void (*)(id, SEL, NSRunLoop *, NSRunLoopMode))method_setImplementation(m3, (IMP)my_dl_add);
	}
	Class mtk = objc_getClass("MTKView");
	if (mtk) {
		Method m4 = class_getInstanceMethod(mtk, @selector(setPreferredFramesPerSecond:));
		if (m4) orig_mtk_setFPS = (void (*)(id, SEL, NSInteger))method_setImplementation(m4, (IMP)my_mtk_setFPS);
	}
	say([NSString stringWithFormat:@"hakios: wallpaper-d81: %s[%d] CADisplayLink/MTKView capped (1 fps) + static stripe rasterizer", getprogname(), getpid()]);
}

static BOOL
off(void)
{
	char args[1024] = "";
	size_t size = sizeof(args) - 1;
	return sysctlbyname("kern.bootargs", args, &size, NULL, 0) == 0 && strstr(args, "wallpaper_raster=0") != NULL;
}

__attribute__((constructor)) static void
start(void)
{
	if (off()) return;
	install_fps_cap();
	static dispatch_source_t timer;
	static unsigned ticks;
	timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
	dispatch_source_set_timer(timer, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC), 2 * NSEC_PER_SEC, NSEC_PER_SEC / 4);
	dispatch_source_set_event_handler(timer, ^{
		if (++ticks <= 15 || ticks % 5 == 0) look();
	});
	dispatch_resume(timer);
}
