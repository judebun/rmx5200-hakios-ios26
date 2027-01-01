/*
 * D85 r14: CoreVideo CVOpenGLESTextureCache interpose for HakiOS OpenGL ES (OSMesa + Zink -> Turnip).
 *
 * Apple's CoreVideo CVOpenGLESTextureCacheCreateTextureFromImage returns -6683
 * (kCVReturnPixelBufferNotOpenGLCompatible) against HakiOS's stand-in EAGLContext, causing
 * Bilibili VOD (IJKSDLGLView) and other OpenGL ES video players to show a black screen with audio.
 *
 * Interpose CVOpenGLESTextureCache* in libhakios-opengl.dylib and upload the CVPixelBuffer plane
 * directly into the current EAGLContext via glGenTextures + glTexImage2D (routed through
 * libhakios-openglcore.dylib -> Mesa OSMesa + Zink -> Turnip GPU).
 */
#import <Foundation/Foundation.h>
#import <CoreVideo/CoreVideo.h>
#import <IOSurface/IOSurfaceRef.h>
#import <OpenGLES/EAGL.h>
#import <OpenGLES/ES2/gl.h>
#import <OpenGLES/ES2/glext.h>
#import <objc/message.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void
cvgl_say(const char *fmt, ...)
{
	static int said;
	if (said++ > 40) return;
	char buf[384];
	int n = snprintf(buf, sizeof(buf), "EnableOpenGL-CV[%s %d]: ", getprogname(), getpid());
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

@interface HakiosCVGLCache : NSObject {
@public
	EAGLContext *_ctx;
	pthread_mutex_t _lock;
	GLuint *_dead;
	size_t _deadCount;
	size_t _deadCap;
	uint8_t *_scratch;
	size_t _scratchCap;
}
- (instancetype)initWithContext:(EAGLContext *)ctx;
- (void)queueDeleteTexture:(GLuint)name;
- (void)flushDead;
- (uint8_t *)scratchOfSize:(size_t)bytes;
@end

@implementation HakiosCVGLCache
- (instancetype)initWithContext:(EAGLContext *)ctx
{
	self = [super init];
	if (self) {
		_ctx = [ctx retain];
		pthread_mutex_init(&_lock, NULL);
	}
	return self;
}
- (void)queueDeleteTexture:(GLuint)name
{
	if (name == 0) return;
	pthread_mutex_lock(&_lock);
	if (_deadCount == _deadCap) {
		size_t ncap = _deadCap ? _deadCap * 2 : 32;
		GLuint *nd = (GLuint *)realloc(_dead, ncap * sizeof(GLuint));
		if (nd) {
			_dead = nd;
			_deadCap = ncap;
		}
	}
	if (_deadCount < _deadCap) {
		_dead[_deadCount++] = name;
	}
	pthread_mutex_unlock(&_lock);
}
- (void)flushDead
{
	pthread_mutex_lock(&_lock);
	if (_deadCount > 0) {
		EAGLContext *prev = [EAGLContext currentContext];
		if (prev != _ctx && _ctx != nil) {
			[EAGLContext setCurrentContext:_ctx];
		}
		glDeleteTextures((GLsizei)_deadCount, _dead);
		_deadCount = 0;
		if (prev != _ctx) {
			[EAGLContext setCurrentContext:prev];
		}
	}
	pthread_mutex_unlock(&_lock);
}
- (uint8_t *)scratchOfSize:(size_t)bytes
{
	if (bytes > _scratchCap) {
		uint8_t *ns = (uint8_t *)realloc(_scratch, bytes);
		if (!ns) return NULL;
		_scratch = ns;
		_scratchCap = bytes;
	}
	return _scratch;
}
- (void)dealloc
{
	[self flushDead];
	free(_dead);
	free(_scratch);
	pthread_mutex_destroy(&_lock);
	[_ctx release];
	[super dealloc];
}
@end

@interface HakiosCVGLTex : NSObject {
@public
	HakiosCVGLCache *_cache;
	GLuint _name;
	GLenum _target;
}
@end

@implementation HakiosCVGLTex
- (void)dealloc
{
	/* Never call glDeleteTextures synchronously here: ijkplayer releases CVOpenGLESTextureRef
	 * right after glDrawArrays() and BEFORE glFlush(); immediate deletion wipes the in-flight
	 * Y/UV texture before Zink draws, producing a 100% green screen! */
	if (_cache && _name) {
		[_cache queueDeleteTexture:_name];
	}
	[_cache release];
	[super dealloc];
}
@end

static CVReturn
hk_CVOpenGLESTextureCacheCreate(
    CFAllocatorRef allocator,
    CFDictionaryRef cacheAttributes,
    CVEAGLContext eaglContext,
    CFDictionaryRef textureAttributes,
    CVOpenGLESTextureCacheRef *cacheOut)
{
	(void)allocator;
	(void)cacheAttributes;
	(void)textureAttributes;
	if (cacheOut == NULL) return kCVReturnInvalidArgument;
	HakiosCVGLCache *c = [[HakiosCVGLCache alloc] initWithContext:(EAGLContext *)eaglContext];
	*cacheOut = (CVOpenGLESTextureCacheRef)c; /* +1 retained */
	cvgl_say("CVOpenGLESTextureCacheCreate(ctx=%p) -> %p (0)", eaglContext, c);
	return kCVReturnSuccess;
}

static void
hk_CVOpenGLESTextureCacheFlush(CVOpenGLESTextureCacheRef textureCache, CVOptionFlags options)
{
	if (textureCache != NULL && [(id)textureCache isKindOfClass:[HakiosCVGLCache class]]) {
		[(HakiosCVGLCache *)textureCache flushDead];
		return;
	}
	CVOpenGLESTextureCacheFlush(textureCache, options);
}

static CVReturn
hk_CVOpenGLESTextureCacheCreateTextureFromImage(
    CFAllocatorRef allocator,
    CVOpenGLESTextureCacheRef textureCache,
    CVImageBufferRef sourceImage,
    CFDictionaryRef textureAttributes,
    GLenum target,
    GLint internalFormat,
    GLsizei width,
    GLsizei height,
    GLenum format,
    GLenum type,
    size_t planeIndex,
    CVOpenGLESTextureRef *textureOut)
{
	if (textureCache == NULL || ![(id)textureCache isKindOfClass:[HakiosCVGLCache class]]) {
		return CVOpenGLESTextureCacheCreateTextureFromImage(
		    allocator, textureCache, sourceImage, textureAttributes,
		    target, internalFormat, width, height, format, type, planeIndex, textureOut);
	}
	if (sourceImage == NULL || textureOut == NULL || width <= 0 || height <= 0) {
		return kCVReturnInvalidArgument;
	}
	HakiosCVGLCache *cache = (HakiosCVGLCache *)textureCache;
	[cache flushDead];

	CVPixelBufferRef pb = (CVPixelBufferRef)sourceImage;

	/*
	 * BGRA/RGBA CVPixelBuffers backed by an IOSurface (e.g. Bilibili's 1179x663 bgrOffscreen
	 * FBO render target, often with type=GL_UNSIGNED_INT_8_8_8_8_REV 0x8367): route through
	 * -[EAGLContext texImageIOSurface:...] in libhakios-openglcore.dylib so glFlush/glFinish
	 * automatically reads the FBO drawing back into the IOSurface for Metal/CoreAnimation!
	 */
	IOSurfaceRef iosurf = CVPixelBufferGetIOSurface(pb);
	if (iosurf != NULL &&
	    (format == GL_RGBA || format == 0x80E1 /* GL_BGRA_EXT */) &&
	    (type == GL_UNSIGNED_BYTE || type == 0x8367 /* GL_UNSIGNED_INT_8_8_8_8_REV */)) {
		EAGLContext *prevCtx = [EAGLContext currentContext];
		EAGLContext *ctx = prevCtx ?: cache->_ctx;
		if (ctx != nil) {
			BOOL switched = (prevCtx != ctx);
			if (switched) {
				[EAGLContext setCurrentContext:ctx];
			}
			GLuint texName = 0;
			glGenTextures(1, &texName);
			glBindTexture(target, texName);
			glTexParameteri(target, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
			glTexParameteri(target, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
			glTexParameteri(target, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
			glTexParameteri(target, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
			SEL sel = sel_registerName("texImageIOSurface:target:internalFormat:width:height:format:type:plane:");
			BOOL ok = ((BOOL (*)(id, SEL, IOSurfaceRef, unsigned long, unsigned long, uint32_t, uint32_t,
			    unsigned long, unsigned long, uint32_t))objc_msgSend)(
			    ctx, sel, iosurf, (unsigned long)target, (unsigned long)internalFormat,
			    (uint32_t)width, (uint32_t)height, (unsigned long)format, (unsigned long)type,
			    (uint32_t)planeIndex);
			if (switched) {
				[EAGLContext setCurrentContext:prevCtx];
			}
			static int rt_logged;
			if (rt_logged++ < 12 || !ok) {
				cvgl_say("CreateTextureFromImage[IOSurface-RT]: surf=%u %dx%d fmt=%#x type=%#x -> tex=%u ok=%d",
				    IOSurfaceGetID(iosurf), width, height, format, type, texName, ok ? 1 : 0);
			}
			if (ok && texName != 0) {
				HakiosCVGLTex *t = [[HakiosCVGLTex alloc] init];
				t->_cache = [cache retain];
				t->_name = texName;
				t->_target = target;
				*textureOut = (CVOpenGLESTextureRef)t;
				return kCVReturnSuccess;
			}
			if (texName != 0) glDeleteTextures(1, &texName);
		}
	}

	size_t bpp = 0;
	GLint glInternal = internalFormat;
	GLenum glFmt = format;
	BOOL swizzleBGRA = NO;

	if (type == GL_UNSIGNED_BYTE || type == 0x8367) {
		if (format == GL_LUMINANCE || format == 0x1903 /* GL_RED_EXT */ || format == GL_ALPHA) {
			bpp = 1;
			if (format == 0x1903) {
				glInternal = 0x1903;
				glFmt = 0x1903;
			} else if (format == GL_LUMINANCE) {
				glInternal = GL_LUMINANCE;
				glFmt = GL_LUMINANCE;
			}
		} else if (format == GL_LUMINANCE_ALPHA || format == 0x8227 /* GL_RG_EXT */) {
			bpp = 2;
			if (format == 0x8227) {
				glInternal = 0x8227;
				glFmt = 0x8227;
			} else {
				glInternal = GL_LUMINANCE_ALPHA;
				glFmt = GL_LUMINANCE_ALPHA;
			}
		} else if (format == GL_RGBA || format == 0x80E1 /* GL_BGRA_EXT */) {
			bpp = 4;
			glInternal = GL_RGBA;
			glFmt = GL_RGBA;
			swizzleBGRA = (format == 0x80E1);
		}
	}
	if (bpp == 0) {
		cvgl_say("CreateTextureFromImage: unsupported fmt=%#x type=%#x internal=%#x %dx%d plane=%zu",
		    format, type, internalFormat, width, height, planeIndex);
		return kCVReturnPixelBufferNotOpenGLCompatible;
	}
	if (CVPixelBufferLockBaseAddress(pb, kCVPixelBufferLock_ReadOnly) != kCVReturnSuccess) {
		return kCVReturnInvalidArgument;
	}
	const uint8_t *src = NULL;
	size_t srcRow = 0;
	if (CVPixelBufferIsPlanar(pb)) {
		src = (const uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, planeIndex);
		srcRow = CVPixelBufferGetBytesPerRowOfPlane(pb, planeIndex);
	} else {
		src = (const uint8_t *)CVPixelBufferGetBaseAddress(pb);
		srcRow = CVPixelBufferGetBytesPerRow(pb);
	}
	if (src == NULL || srcRow < (size_t)width * bpp) {
		CVPixelBufferUnlockBaseAddress(pb, kCVPixelBufferLock_ReadOnly);
		return kCVReturnInvalidArgument;
	}

	size_t tight = (size_t)width * bpp;
	const void *uploadPtr = src;
	pthread_mutex_lock(&cache->_lock);
	if (swizzleBGRA || srcRow != tight) {
		uint8_t *dst = [cache scratchOfSize:tight * (size_t)height];
		if (dst == NULL) {
			pthread_mutex_unlock(&cache->_lock);
			CVPixelBufferUnlockBaseAddress(pb, kCVPixelBufferLock_ReadOnly);
			return kCVReturnAllocationFailed;
		}
		for (GLsizei y = 0; y < height; y++) {
			const uint8_t *from = src + (size_t)y * srcRow;
			uint8_t *to = dst + (size_t)y * tight;
			if (swizzleBGRA) {
				for (GLsizei x = 0; x < width; x++) {
					to[4 * x + 0] = from[4 * x + 2];
					to[4 * x + 1] = from[4 * x + 1];
					to[4 * x + 2] = from[4 * x + 0];
					to[4 * x + 3] = from[4 * x + 3];
				}
			} else {
				memcpy(to, from, tight);
			}
		}
		uploadPtr = dst;
	}

	EAGLContext *prevCtx = [EAGLContext currentContext];
	BOOL switched = (prevCtx == nil && cache->_ctx != nil);
	if (switched) {
		[EAGLContext setCurrentContext:cache->_ctx];
	}
	GLint prevAlign = 4;
	glGetIntegerv(GL_UNPACK_ALIGNMENT, &prevAlign);
	glPixelStorei(GL_UNPACK_ALIGNMENT, 1);

	GLuint texName = 0;
	glGenTextures(1, &texName);
	glBindTexture(target, texName);
	glTexParameteri(target, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
	glTexParameteri(target, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
	glTexParameteri(target, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
	glTexParameteri(target, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
	glTexImage2D(target, 0, glInternal, width, height, 0, glFmt, type, uploadPtr);
	GLenum glErr = glGetError();

	glPixelStorei(GL_UNPACK_ALIGNMENT, prevAlign);
	if (switched) {
		[EAGLContext setCurrentContext:prevCtx];
	}
	pthread_mutex_unlock(&cache->_lock);
	CVPixelBufferUnlockBaseAddress(pb, kCVPixelBufferLock_ReadOnly);

	if (texName == 0) {
		return kCVReturnAllocationFailed;
	}
	HakiosCVGLTex *t = [[HakiosCVGLTex alloc] init];
	t->_cache = [cache retain];
	t->_name = texName;
	t->_target = target;
	*textureOut = (CVOpenGLESTextureRef)t; /* +1 retained */

	static int ok_logged;
	if (ok_logged++ < 8 || glErr != 0) {
		cvgl_say("CreateTextureFromImage: %dx%d plane=%zu fmt=%#x -> tex=%u err=%#x",
		    width, height, planeIndex, format, texName, glErr);
	}
	return kCVReturnSuccess;
}

static GLenum
hk_CVOpenGLESTextureGetTarget(CVOpenGLESTextureRef image)
{
	if (image != NULL && [(id)image isKindOfClass:[HakiosCVGLTex class]]) {
		return ((HakiosCVGLTex *)image)->_target;
	}
	return CVOpenGLESTextureGetTarget(image);
}

static GLuint
hk_CVOpenGLESTextureGetName(CVOpenGLESTextureRef image)
{
	if (image != NULL && [(id)image isKindOfClass:[HakiosCVGLTex class]]) {
		return ((HakiosCVGLTex *)image)->_name;
	}
	return CVOpenGLESTextureGetName(image);
}

static Boolean
hk_CVOpenGLESTextureIsFlipped(CVOpenGLESTextureRef image)
{
	if (image != NULL && [(id)image isKindOfClass:[HakiosCVGLTex class]]) {
		return true;
	}
	return CVOpenGLESTextureIsFlipped(image);
}

static void
hk_CVOpenGLESTextureGetCleanTexCoords(
    CVOpenGLESTextureRef image,
    GLfloat lowerLeft[2],
    GLfloat lowerRight[2],
    GLfloat upperRight[2],
    GLfloat upperLeft[2])
{
	if (image != NULL && [(id)image isKindOfClass:[HakiosCVGLTex class]]) {
		if (lowerLeft)  { lowerLeft[0]  = 0.0f; lowerLeft[1]  = 1.0f; }
		if (lowerRight) { lowerRight[0] = 1.0f; lowerRight[1] = 1.0f; }
		if (upperRight) { upperRight[0] = 1.0f; upperRight[1] = 0.0f; }
		if (upperLeft)  { upperLeft[0]  = 0.0f; upperLeft[1]  = 0.0f; }
		return;
	}
	CVOpenGLESTextureGetCleanTexCoords(image, lowerLeft, lowerRight, upperRight, upperLeft);
}

struct interpose_entry {
	const void *replacement;
	const void *original;
};

__attribute__((used, section("__DATA,__interpose")))
static const struct interpose_entry cvgl_interposes[] = {
	{ (const void *)hk_CVOpenGLESTextureCacheCreate, (const void *)CVOpenGLESTextureCacheCreate },
	{ (const void *)hk_CVOpenGLESTextureCacheFlush, (const void *)CVOpenGLESTextureCacheFlush },
	{ (const void *)hk_CVOpenGLESTextureCacheCreateTextureFromImage, (const void *)CVOpenGLESTextureCacheCreateTextureFromImage },
	{ (const void *)hk_CVOpenGLESTextureGetTarget, (const void *)CVOpenGLESTextureGetTarget },
	{ (const void *)hk_CVOpenGLESTextureGetName, (const void *)CVOpenGLESTextureGetName },
	{ (const void *)hk_CVOpenGLESTextureIsFlipped, (const void *)CVOpenGLESTextureIsFlipped },
	{ (const void *)hk_CVOpenGLESTextureGetCleanTexCoords, (const void *)CVOpenGLESTextureGetCleanTexCoords },
};
