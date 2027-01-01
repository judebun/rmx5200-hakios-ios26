/*
 * D85 r19: Bilibili (bili-universal) zero-copy AVSampleBufferDisplayLayer fix (libhakios-bili.dylib).
 *
 * Reference (Allenwdk/UniXNU-uke scripts/patch-bilibili-sample-buffer.py):
 *   -[BFCPlayerControllerV2 renderForItem:] selects 3 for offscreen OpenGL ES (bgrOffscreen).
 *   Selection 0 follows the app's existing IJKSampleBufferWrapView (AVSampleBufferDisplayLayer) path,
 *   bypassing OpenGL ES completely -> zero-copy fb_yuv, 0 green frames, 0 CPU readback lag!
 */
#import <Foundation/Foundation.h>
#import <AVFoundation/AVFoundation.h>
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#import <QuartzCore/QuartzCore.h>
#import <VideoToolbox/VideoToolbox.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void
bili_say(const char *fmt, ...)
{
	static int count;
	if (count++ > 2000) return;
	char buf[420];
	int n = snprintf(buf, sizeof(buf), "hakios-bili: %s[%d]: ", getprogname(), getpid());
	va_list ap;
	va_start(ap, fmt);
	n += vsnprintf(buf + n, sizeof(buf) - (size_t)n, fmt, ap);
	va_end(ap);
	if (n > (int)sizeof(buf) - 2) n = (int)sizeof(buf) - 2;
	buf[n++] = '\n';
	int fd = open("/dev/console", O_WRONLY | O_NOCTTY | O_NONBLOCK);
	if (fd >= 0) {
		write(fd, buf, (size_t)n);
		close(fd);
	}
}

static long long (*orig_render_for_item_int)(id, SEL, id);
static long long
my_render_for_item_int(id self, SEL _cmd, id item)
{
	long long r = orig_render_for_item_int ? orig_render_for_item_int(self, _cmd, item) : 0;
	bili_say("-[BFCPlayerControllerV2 renderForItem:] orig=%lld -> forcing 0 (IJKSampleBufferWrapView)", r);
	return 0;
}

static id (*orig_render_for_item_obj)(id, SEL, id);
static id
my_render_for_item_obj(id self, SEL _cmd, id item)
{
	id r = orig_render_for_item_obj ? orig_render_for_item_obj(self, _cmd, item) : nil;
	bili_say("-[BFCPlayerControllerV2 renderForItem:] returned obj=%s (%p)", r ? object_getClassName(r) : "nil", r);
	return r;
}

static void (*orig_set_render_type)(id, SEL, long long);
static void
my_set_render_type(id self, SEL _cmd, long long rt)
{
	bili_say("-[%s %s] orig=%lld -> forcing 0 (SampleBuffer)", object_getClassName(self), sel_getName(_cmd), rt);
	if (orig_set_render_type) {
		orig_set_render_type(self, _cmd, 0);
	}
}

static long long (*orig_get_render_type)(id, SEL);
static long long
my_get_render_type(id self, SEL _cmd)
{
	long long r = orig_get_render_type ? orig_get_render_type(self, _cmd) : 0;
	static int logged;
	if (logged++ < 8) {
		bili_say("-[%s %s] orig=%lld -> forcing 0 (SampleBuffer)", object_getClassName(self), sel_getName(_cmd), r);
	}
	return 0;
}

static void
dump_cls_render_methods(const char *name)
{
	Class c = objc_getClass(name);
	if (c == Nil) {
		bili_say("class %s: NOT FOUND", name);
		return;
	}
	unsigned int n = 0;
	Method *ms = class_copyMethodList(c, &n);
	bili_say("== %s (%u methods) ==", name, n);
	for (unsigned int i = 0; i < n; i++) {
		const char *sname = sel_getName(method_getName(ms[i]));
		const char *types = method_getTypeEncoding(ms[i]) ?: "?";
		if (strstr(sname, "render") || strstr(sname, "Render") ||
		    strstr(sname, "SampleBuffer") || strstr(sname, "sampleBuffer") ||
		    strstr(sname, "initWith")) {
			bili_say("  -[%s %s] %s", name, sname, types);
		}
	}
	if (ms) free(ms);
}

static void (*orig_opt_int)(id, SEL, int64_t, id, int);
static void
my_opt_int(id self, SEL _cmd, int64_t val, id key, int cat)
{
	if ([key isKindOfClass:[NSString class]]) {
		const char *ks = [(NSString *)key UTF8String];
		if (ks != NULL) {
			if (strcmp(ks, "videotoolbox") == 0 || strcmp(ks, "videotoolbox-async") == 0 ||
			    strstr(ks, "videotoolbox") != NULL || strstr(ks, "hw_dec") != NULL ||
			    strstr(ks, "hwdec") != NULL) {
				bili_say("IJKFFOptions opt[%d] '%s' %lld -> forcing 0 (FFmpeg soft-decode)", cat, ks, (long long)val);
				val = 0;
			} else if (strstr(ks, "render") || strstr(ks, "codec") || strstr(ks, "vt") || strstr(ks, "decode")) {
				bili_say("IJKFFOptions opt[%d] '%s' = %lld", cat, ks, (long long)val);
			}
		}
	}
	if (orig_opt_int) {
		orig_opt_int(self, _cmd, val, key, cat);
	}
}

static void (*orig_player_opt_int)(id, SEL, int64_t, id);
static void
my_player_opt_int(id self, SEL _cmd, int64_t val, id key)
{
	if ([key isKindOfClass:[NSString class]]) {
		const char *ks = [(NSString *)key UTF8String];
		if (ks != NULL) {
			if (strcmp(ks, "videotoolbox") == 0 || strcmp(ks, "videotoolbox-async") == 0 ||
			    strstr(ks, "videotoolbox") != NULL || strstr(ks, "hw_dec") != NULL ||
			    strstr(ks, "hwdec") != NULL) {
				bili_say("IJKFFOptions playerOpt '%s' %lld -> forcing 0 (FFmpeg soft-decode)", ks, (long long)val);
				val = 0;
			} else if (strstr(ks, "render") || strstr(ks, "codec") || strstr(ks, "vt") || strstr(ks, "decode")) {
				bili_say("IJKFFOptions playerOpt '%s' = %lld", ks, (long long)val);
			}
		}
	}
	if (orig_player_opt_int) {
		orig_player_opt_int(self, _cmd, val, key);
	}
}

static void
fourcc_to_str(uint32_t fcc, char out[5])
{
	out[0] = (char)((fcc >> 24) & 0xff);
	out[1] = (char)((fcc >> 16) & 0xff);
	out[2] = (char)((fcc >> 8) & 0xff);
	out[3] = (char)(fcc & 0xff);
	for (int i = 0; i < 4; i++) {
		if ((unsigned char)out[i] < 0x20 || (unsigned char)out[i] > 0x7e) out[i] = '?';
	}
	out[4] = '\0';
}

/*
 * D85 r21: Report AV1 / HEVC / VP9 hardware decode as unsupported so Bilibili's
 * playurl/codec selector requests clean 8-bit H.264 (avc1) streams instead of
 * AV1 / 10-bit HEVC HDR streams that turn green in videocodecd.
 * IMPORTANT: Do NOT block VTDecompressionSessionCreate (causes teardown deadlock).
 */
static Boolean
my_VTIsHardwareDecodeSupported(CMVideoCodecType codecType)
{
	static int log_cnt;
	char fcc[5];
	fourcc_to_str((uint32_t)codecType, fcc);
	if (codecType == 0x61763031u /* 'av01' */ ||
	    codecType == 0x76703039u /* 'vp09' */) {
		if (log_cnt++ < 24) {
			bili_say("VTIsHardwareDecodeSupported('%s' 0x%08x) -> false (use H.264/HEVC via libhakios-videodec)", fcc, (unsigned)codecType);
		}
		return false;
	}
	Boolean r = VTIsHardwareDecodeSupported(codecType);
	if (log_cnt++ < 24) {
		bili_say("VTIsHardwareDecodeSupported('%s' 0x%08x) -> %d (passthrough)", fcc, (unsigned)codecType, (int)r);
	}
	return r;
}

__attribute__((used, section("__DATA,__interpose")))
static const struct {
	const void *replacement;
	const void *replacee;
} interpose_vt_hw[] = {
	{ (const void *)my_VTIsHardwareDecodeSupported, (const void *)VTIsHardwareDecodeSupported },
};

static void (*orig_enqueue_sb)(id, SEL, CMSampleBufferRef);
static void
my_enqueue_sb(id self, SEL _cmd, CMSampleBufferRef sbuf)
{
	/*
	 * D85 r27: Prevent QuartzCore (backboardd) from promoting AVSampleBufferDisplayLayer
	 * to a separate hardware YUV overlay (L2 '420v'). Plane opacity=0.999f was still
	 * promoted to L2 (causing 301 ms/frame = 3 FPS CPU reads of uncached L1 BGRA!).
	 * Setting cornerRadius=0.5 + masksToBounds=YES disqualifies hardware overlay promotion
	 * in QuartzCore so Adreno 840 GPU always composites 420v into L1 BGRA -> 100% fb_direct!
	 */
	CALayer *layer = (CALayer *)self;
	if (layer.cornerRadius < 0.5 || !layer.masksToBounds) {
		[CATransaction begin];
		[CATransaction setDisableActions:YES];
		layer.cornerRadius = 0.5;
		layer.masksToBounds = YES;
		[CATransaction commit];
	}
	if (sbuf != NULL) {
		static uint32_t last_sub, last_pix;
		static int32_t last_w, last_h;
		static int sb_changes, ooo_logs;
		static double last_pts = -1.0;
		CMFormatDescriptionRef fmt = CMSampleBufferGetFormatDescription(sbuf);
		uint32_t sub = fmt ? (uint32_t)CMFormatDescriptionGetMediaSubType(fmt) : 0;
		CMVideoDimensions dim = fmt ? CMVideoFormatDescriptionGetDimensions(fmt) : (CMVideoDimensions){0, 0};
		CVImageBufferRef img = CMSampleBufferGetImageBuffer(sbuf);
		uint32_t pix = img ? (uint32_t)CVPixelBufferGetPixelFormatType(img) : 0;
		CMTime tpts = CMSampleBufferGetPresentationTimeStamp(sbuf);
		double pts = CMTIME_IS_NUMERIC(tpts) ? CMTimeGetSeconds(tpts) : -1.0;
		if ((sub != last_sub || dim.width != last_w || dim.height != last_h || pix != last_pix) && sb_changes < 200) {
			last_sub = sub; last_w = dim.width; last_h = dim.height; last_pix = pix;
			last_pts = pts;
			sb_changes++;
			char s_fcc[5], p_fcc[5];
			fourcc_to_str(sub, s_fcc);
			fourcc_to_str(pix, p_fcc);
			bili_say("enqueueSampleBuffer[%d]: sub='%s' %dx%d img=%d pix='%s'(0x%08x) pts=%.3f",
			    sb_changes, s_fcc, (int)dim.width, (int)dim.height, img != NULL ? 1 : 0, p_fcc, (unsigned)pix, pts);
		} else if (pts >= 0.0 && last_pts >= 0.0) {
			if (pts < last_pts - 0.005 && last_pts - pts < 2.0 && ooo_logs < 24) {
				ooo_logs++;
				bili_say("enqueueSampleBuffer OOO[%d]: pts=%.3f < last_pts=%.3f (dt=%.3f)",
				    ooo_logs, pts, last_pts, pts - last_pts);
			}
			last_pts = pts;
		}
	}
	if (orig_enqueue_sb) {
		orig_enqueue_sb(self, _cmd, sbuf);
	}
}

static double
my_edr_headroom_one(id self, SEL _cmd)
{
	(void)self; (void)_cmd;
	return 1.0;
}

static void (*orig_set_edr)(id, SEL, BOOL);
static void
my_set_edr(id self, SEL _cmd, BOOL edr)
{
	static int edr_logs;
	if (edr && edr_logs++ < 16) {
		bili_say("-[CAMetalLayer setWantsExtendedDynamicRangeContent:YES] -> forcing NO (SDR tone-mapping)");
	}
	if (orig_set_edr) {
		orig_set_edr(self, _cmd, NO);
	}
}

static BOOL
my_get_edr_no(id self, SEL _cmd)
{
	(void)self; (void)_cmd;
	return NO;
}

static void
install_bili_hooks(void)
{
	Class pc = objc_getClass("BFCPlayerControllerV2");
	if (pc != Nil) {
		Method m = class_getInstanceMethod(pc, sel_registerName("renderForItem:"));
		if (m != NULL) {
			const char *t = method_getTypeEncoding(m) ?: "";
			bili_say("found -[BFCPlayerControllerV2 renderForItem:] types='%s'", t);
			if (t[0] == '@') {
				orig_render_for_item_obj = (id (*)(id, SEL, id))method_setImplementation(m, (IMP)my_render_for_item_obj);
			} else {
				orig_render_for_item_int = (long long (*)(id, SEL, id))method_setImplementation(m, (IMP)my_render_for_item_int);
			}
		} else {
			bili_say("BFCPlayerControllerV2 found, but renderForItem: missing");
		}
		dump_cls_render_methods("BFCPlayerControllerV2");
	} else {
		bili_say("BFCPlayerControllerV2 NOT FOUND");
	}

	/* Also hook any setRenderType: / renderType on IJKVideoRenderer / BBPlayerRenderConfiguration */
	const char *extra[] = { "IJKVideoRenderer", "BBPlayerRenderConfiguration", "IJKSampleBufferWrapView" };
	for (size_t i = 0; i < sizeof(extra) / sizeof(extra[0]); i++) {
		Class c = objc_getClass(extra[i]);
		if (c == Nil) continue;
		Method ms = class_getInstanceMethod(c, sel_registerName("setRenderType:"));
		if (ms != NULL && orig_set_render_type == NULL) {
			orig_set_render_type = (void (*)(id, SEL, long long))method_setImplementation(ms, (IMP)my_set_render_type);
			bili_say("hooked -[%s setRenderType:]", extra[i]);
		}
		Method mg = class_getInstanceMethod(c, sel_registerName("renderType"));
		if (mg != NULL && orig_get_render_type == NULL) {
			orig_get_render_type = (long long (*)(id, SEL))method_setImplementation(mg, (IMP)my_get_render_type);
			bili_say("hooked -[%s renderType]", extra[i]);
		}
		dump_cls_render_methods(extra[i]);
	}
	Class opt = objc_getClass("IJKFFOptions");
	if (opt != Nil) {
		Method mo1 = class_getInstanceMethod(opt, sel_registerName("setOptionIntValue:forKey:ofCategory:"));
		if (mo1 != NULL) {
			orig_opt_int = (void (*)(id, SEL, int64_t, id, int))method_setImplementation(mo1, (IMP)my_opt_int);
			bili_say("hooked -[IJKFFOptions setOptionIntValue:forKey:ofCategory:]");
		}
		Method mo2 = class_getInstanceMethod(opt, sel_registerName("setPlayerOptionIntValue:forKey:"));
		if (mo2 != NULL) {
			orig_player_opt_int = (void (*)(id, SEL, int64_t, id))method_setImplementation(mo2, (IMP)my_player_opt_int);
			bili_say("hooked -[IJKFFOptions setPlayerOptionIntValue:forKey:]");
		}
	} else {
		bili_say("IJKFFOptions NOT FOUND");
	}
	Class sbdl = objc_getClass("AVSampleBufferDisplayLayer");
	if (sbdl != Nil) {
		Method me = class_getInstanceMethod(sbdl, sel_registerName("enqueueSampleBuffer:"));
		if (me != NULL) {
			orig_enqueue_sb = (void (*)(id, SEL, CMSampleBufferRef))method_setImplementation(me, (IMP)my_enqueue_sb);
			bili_say("hooked -[AVSampleBufferDisplayLayer enqueueSampleBuffer:]");
		}
	}
	/* D85 r30: Clamp EDR headroom to 1.0 (SDR) so 10-bit HDR videos (Douyin/Bilibili) run HDR->SDR tone-mapping instead of clipping highlights */
	Class scr = objc_getClass("UIScreen");
	if (scr != Nil) {
		Method m1 = class_getInstanceMethod(scr, sel_registerName("potentialEDRHeadroom"));
		if (m1 != NULL) method_setImplementation(m1, (IMP)my_edr_headroom_one);
		Method m2 = class_getInstanceMethod(scr, sel_registerName("currentEDRHeadroom"));
		if (m2 != NULL) method_setImplementation(m2, (IMP)my_edr_headroom_one);
		bili_say("clamped UIScreen potentialEDRHeadroom/currentEDRHeadroom -> 1.0 (SDR)");
	}
	Class ml = objc_getClass("CAMetalLayer");
	if (ml != Nil) {
		Method m3 = class_getInstanceMethod(ml, sel_registerName("setWantsExtendedDynamicRangeContent:"));
		if (m3 != NULL) {
			orig_set_edr = (void (*)(id, SEL, BOOL))method_setImplementation(m3, (IMP)my_set_edr);
		}
		Method m4 = class_getInstanceMethod(ml, sel_registerName("wantsExtendedDynamicRangeContent"));
		if (m4 != NULL) {
			method_setImplementation(m4, (IMP)my_get_edr_no);
		}
		bili_say("hooked CAMetalLayer wantsExtendedDynamicRangeContent -> NO");
	}
}

__attribute__((constructor))
static void
hakios_bili_init(void)
{
	install_bili_hooks();
	bili_say("loaded (D85 r30 SampleBuffer=0 + SDR EDR clamp + AV1/VP9 filter)");
}
