/*
 * mg_cell_d81:
 *  1) One-time refresh of stale N104AP (iPhone 11) MobileGestalt cache on persistent UFS var
 *     so MobileGestaltHelper regenerates CacheData natively from our D83AP (iPhone 15 Pro) ADT.
 *  2) Populate MobileGestalt CacheExtra for iPhone 15 Pro (iPhone16,1, D83AP, MTU73, A2848, LL/A),
 *     cellular-data, personal-hotspot, and dual-SIM capabilities.
 */
#include <CoreFoundation/CoreFoundation.h>
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <unistd.h>

#define CACHE "/private/var/containers/Shared/SystemGroup/systemgroup.com.apple.mobilegestaltcache/Library/Caches/com.apple.MobileGestalt.plist"
#define RESET_MARKER "/private/var/.d81_mg_d83_reset_v1"
#define ARTWORK_TRAITS_KEY "oPeik/9e8lQWMszEjbPzng"

extern CFTypeRef MGCopyAnswer(CFStringRef question, CFDictionaryRef options) __attribute__((weak_import));
extern Boolean MGGetBoolAnswer(CFStringRef question) __attribute__((weak_import));

static struct stat st;

static CFPropertyListRef
load_plist(const char *path)
{
	FILE *f = fopen(path, "rb");
	CFPropertyListRef p = NULL;
	unsigned char *buf;
	long size;

	if (f == NULL) {
		return NULL;
	}
	fseek(f, 0, SEEK_END);
	size = ftell(f);
	fseek(f, 0, SEEK_SET);
	buf = size > 0 ? malloc((size_t)size) : NULL;
	if (buf != NULL && fread(buf, 1, (size_t)size, f) == (size_t)size) {
		CFDataRef data = CFDataCreate(NULL, buf, size);
		p = CFPropertyListCreateWithData(NULL, data, kCFPropertyListMutableContainersAndLeaves, NULL, NULL);
		CFRelease(data);
	}
	free(buf);
	fclose(f);
	if (p != NULL && CFGetTypeID(p) != CFDictionaryGetTypeID()) {
		CFRelease(p);
		p = NULL;
	}
	return p;
}

static CFMutableDictionaryRef
load_cache(int wait_sec)
{
	for (int t = 0;; t++) {
		CFMutableDictionaryRef cache = (stat(CACHE, &st) == 0 && st.st_size > 0) ? (CFMutableDictionaryRef)load_plist(CACHE) : NULL;
		if (cache != NULL && CFDictionaryGetValue(cache, CFSTR("CacheData")) != NULL) {
			return cache;
		}
		if (cache != NULL) {
			CFRelease(cache);
		}
		if (t >= wait_sec) {
			printf("mg_cell: no MobileGestalt cache at %s after %d s\n", CACHE, wait_sec);
			return NULL;
		}
		sleep(1);
	}
}

static int
save_cache(CFMutableDictionaryRef cache)
{
	CFDataRef out = CFPropertyListCreateData(NULL, cache, kCFPropertyListBinaryFormat_v1_0, 0, NULL);
	char tmp[sizeof(CACHE) + 16];
	FILE *f;

	snprintf(tmp, sizeof(tmp), "%s.mg_cell", CACHE);
	f = out != NULL ? fopen(tmp, "wb") : NULL;
	if (f == NULL || fwrite(CFDataGetBytePtr(out), 1, (size_t)CFDataGetLength(out), f) != (size_t)CFDataGetLength(out) ||
	    fclose(f) != 0) {
		printf("mg_cell: could not write %s: %s\n", tmp, strerror(errno));
		unlink(tmp);
		if (out != NULL) CFRelease(out);
		return 2;
	}
	CFRelease(out);
	chown(tmp, st.st_uid, st.st_gid);
	chmod(tmp, st.st_mode & 07777);
	if (rename(tmp, CACHE) != 0) {
		printf("mg_cell: could not replace %s: %s\n", CACHE, strerror(errno));
		unlink(tmp);
		return 2;
	}
	return 0;
}

static void
respring_once(void)
{
	int mib[3] = { CTL_KERN, KERN_PROC, KERN_PROC_ALL };
	size_t size = 0;
	struct kinfo_proc *procs;

	if (sysctl(mib, 3, NULL, &size, NULL, 0) != 0 || (procs = malloc(size + 64 * sizeof(*procs))) == NULL) {
		return;
	}
	size += 64 * sizeof(*procs);
	if (sysctl(mib, 3, procs, &size, NULL, 0) == 0) {
		for (size_t k = 0; k < size / sizeof(*procs); k++) {
			if (strcmp(procs[k].kp_proc.p_comm, "SpringBoard") == 0) {
				unlink("/var/mobile/tmp/tweaks-starting");
				printf("mg_cell: restarting SpringBoard[%d] for updated ArtworkDeviceSubType=2556\n", procs[k].kp_proc.p_pid);
				kill(procs[k].kp_proc.p_pid, SIGTERM);
			}
		}
	}
	free(procs);
}

static void
log_mg_val(const char *label, CFStringRef key)
{
	if (MGCopyAnswer == NULL) return;
	CFTypeRef v = MGCopyAnswer(key, NULL);
	char buf[256] = "(nil)";
	if (v != NULL) {
		if (CFGetTypeID(v) == CFStringGetTypeID()) {
			CFStringGetCString((CFStringRef)v, buf, sizeof(buf), kCFStringEncodingUTF8);
		} else if (CFGetTypeID(v) == CFNumberGetTypeID()) {
			double d = 0;
			CFNumberGetValue((CFNumberRef)v, kCFNumberFloat64Type, &d);
			snprintf(buf, sizeof(buf), "%.2f", d);
		} else if (CFGetTypeID(v) == CFBooleanGetTypeID()) {
			snprintf(buf, sizeof(buf), "%s", CFBooleanGetValue((CFBooleanRef)v) ? "TRUE" : "false");
		} else {
			CFStringRef desc = CFCopyDescription(v);
			if (desc != NULL) {
				CFStringGetCString(desc, buf, sizeof(buf), kCFStringEncodingUTF8);
				CFRelease(desc);
			} else {
				snprintf(buf, sizeof(buf), "(type %lu)", (unsigned long)CFGetTypeID(v));
			}
		}
		CFRelease(v);
	}
	printf("mg_cell: live MGCopyAnswer(%s) = %s\n", label, buf);
}

int
main(void)
{
	setvbuf(stdout, NULL, _IOLBF, 0);

	/* One-time flush of stale N104AP (iPhone 11) CacheData on UFS so MobileGestaltHelper rebuilds from D83AP ADT */
	if (stat(RESET_MARKER, &st) != 0) {
		if (stat(CACHE, &st) == 0) {
			if (unlink(CACHE) == 0) {
				printf("mg_cell: removed stale MobileGestalt cache for D83AP regeneration\n");
			} else {
				printf("mg_cell: unlink(%s) failed: %s\n", CACHE, strerror(errno));
			}
		}
		FILE *mf = fopen(RESET_MARKER, "w");
		if (mf != NULL) {
			fputs("d83ap\n", mf);
			fclose(mf);
		}
		/* Trigger MobileGestaltHelper regeneration */
		if (MGCopyAnswer != NULL) {
			CFTypeRef t = MGCopyAnswer(CFSTR("ProductType"), NULL);
			if (t != NULL) CFRelease(t);
		}
	}

	CFMutableDictionaryRef cache = load_cache(180);
	if (cache == NULL) {
		return 1;
	}
	CFMutableDictionaryRef extra = (CFMutableDictionaryRef)CFDictionaryGetValue(cache, CFSTR("CacheExtra"));
	if (extra == NULL || CFGetTypeID(extra) != CFDictionaryGetTypeID()) {
		extra = CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
		CFDictionarySetValue(cache, CFSTR("CacheExtra"), extra);
		CFRelease(extra);
		extra = (CFMutableDictionaryRef)CFDictionaryGetValue(cache, CFSTR("CacheExtra"));
	}

	static const struct { const char *hash; const char *name; } bool_keys[] = {
		{ "L5al7b+7JATD/izSJeH0aQ", "cellular-data" },
		{ "wlxZYdEZITDTzgs/OnnV+Q", "personal-hotspot" },
		{ "ZApuwHXWV8RCz0iVzMnqLw", "telephony" },
		{ "V3uadqnEGILtPkfVTZsWjQ", "cellular-telephony-capability" },
		{ "A9d+erLIwjQmgYwDSbYbuA", "DeviceSupportsDualSIM" },
		{ "T+sEsrWmgm6xSOAWZplWmg", "dual-sim" },
		{ "cBNd5EYZiAVzjofvXmAH5A", "IsDualSimCapable" },
		{ "li+w2foswFu0srn5UxdOug", "arm64e" },
		{ "f+PE44W6AO2UENJk3p2s5A", "SupportsLowPowerMode" },
		{ "8fyX2yEg28cYgJ10Yl+ueA", "QuickNoteCapability" },
		{ "jdLgKT+0BZmGrzd9J0cuPA", "camera-flash" },
		{ "YlEtTtHlNesRBMal1CqRaA", "DeviceSupportsDynamicIsland" },
	};
	static const struct { const char *hash; const char *name; const char *val; } str_keys[] = {
		{ "h9jDsbgj7xIVeIQ8S3/X3Q", "ProductType", "iPhone16,1" },
		{ "/YYygAofPDbhrwToVsXdeA", "HWModelStr", "D83AP" },
		{ "aS/S7hCcobxbRgwdTuv4bw", "MarketingName", "iPhone 15 Pro" },
		{ "mjzObL3exJ2SWJHzmIcrBw", "ModelName", "iPhone 15 Pro" },
		{ "D0cJ8r7U5zve6uA6QbOiLA", "ModelNumber", "MTU73" },
		{ "97JDvERpVwO+GHtthIh7hA", "RegulatoryModelNumber", "A2848" },
		{ "zHeENZu+wbg7PUprwNwBWg", "RegionInfo", "LL/A" },
		{ "h63QSdBCiT/z0WU6rdQv6Q", "RegionCode", "LL" },
	};
	static const struct { const char *hash; const char *name; int32_t val; } int_keys[] = {
		{ "EHN+N4Z0jXcdIpE1Mocu6w", "DeviceSubType", 2556 },
	};

	int changed = 0;
	int artwork_changed = 0;

	/* Remove obsolete top-level ANzN7NmUJK/pJ4axM2TJqg (ArtworkDeviceSubType lives inside oPeik/9e8lQWMszEjbPzng!) */
	if (CFDictionaryGetValue(extra, CFSTR("ANzN7NmUJK/pJ4axM2TJqg")) != NULL) {
		CFDictionaryRemoveValue(extra, CFSTR("ANzN7NmUJK/pJ4axM2TJqg"));
		changed = 1;
	}

	/*
	 * Set ArtworkDeviceSubType = 2556 inside CacheExtra["oPeik/9e8lQWMszEjbPzng"] (ArtworkTraits dictionary),
	 * matching mg_extra.c so MobilePhone dialer and UIKit/SpringBoard get native iPhone 15 Pro (393x852 @3x) layout
	 * instead of falling back to tiny 4-inch iPhone SE geometry!
	 */
	{
		CFStringRef ak = CFSTR(ARTWORK_TRAITS_KEY);
		CFTypeRef cur = CFDictionaryGetValue(extra, ak);
		CFMutableDictionaryRef ad = NULL;

		if (cur != NULL && CFGetTypeID(cur) == CFDictionaryGetTypeID()) {
			ad = (CFMutableDictionaryRef)cur;
		} else {
			CFTypeRef live_at = (MGCopyAnswer != NULL) ? MGCopyAnswer(CFSTR("ArtworkTraits"), NULL) : NULL;
			if (live_at != NULL && CFGetTypeID(live_at) == CFDictionaryGetTypeID()) {
				ad = CFDictionaryCreateMutableCopy(NULL, 0, (CFDictionaryRef)live_at);
				printf("mg_cell: seeded %s from live MGCopyAnswer(ArtworkTraits)\n", ARTWORK_TRAITS_KEY);
			} else {
				ad = CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
				int64_t idiom = 1, scale = 3, gamut = 0, dyn = 1, memcls = 3;
				CFNumberRef n_idiom = CFNumberCreate(NULL, kCFNumberLongLongType, &idiom);
				CFNumberRef n_scale = CFNumberCreate(NULL, kCFNumberLongLongType, &scale);
				CFNumberRef n_gamut = CFNumberCreate(NULL, kCFNumberLongLongType, &gamut);
				CFNumberRef n_dyn = CFNumberCreate(NULL, kCFNumberLongLongType, &dyn);
				CFNumberRef n_mem = CFNumberCreate(NULL, kCFNumberLongLongType, &memcls);
				CFDictionarySetValue(ad, CFSTR("ArtworkDeviceIdiom"), n_idiom);
				CFDictionarySetValue(ad, CFSTR("ArtworkDeviceProductDescription"), CFSTR("iPhone 15 Pro"));
				CFDictionarySetValue(ad, CFSTR("ArtworkDeviceScaleFactor"), n_scale);
				CFDictionarySetValue(ad, CFSTR("ArtworkDisplayGamut"), n_gamut);
				CFDictionarySetValue(ad, CFSTR("ArtworkDynamicDisplayMode"), n_dyn);
				CFDictionarySetValue(ad, CFSTR("CompatibleDeviceFallback"), CFSTR("iPhone16,1"));
				CFDictionarySetValue(ad, CFSTR("DevicePerformanceMemoryClass"), n_mem);
				CFRelease(n_idiom); CFRelease(n_scale); CFRelease(n_gamut); CFRelease(n_dyn); CFRelease(n_mem);
				printf("mg_cell: created D83AP ArtworkTraits dict at CacheExtra[%s]\n", ARTWORK_TRAITS_KEY);
			}
			if (live_at != NULL) CFRelease(live_at);
			CFDictionarySetValue(extra, ak, ad);
			CFRelease(ad);
			ad = (CFMutableDictionaryRef)CFDictionaryGetValue(extra, ak);
			changed = 1;
			artwork_changed = 1;
		}
		if (ad != NULL) {
			long long old_sub = -1, want_sub = 2556;
			CFTypeRef cur_sub = CFDictionaryGetValue(ad, CFSTR("ArtworkDeviceSubType"));
			if (cur_sub != NULL && CFGetTypeID(cur_sub) == CFNumberGetTypeID()) {
				CFNumberGetValue((CFNumberRef)cur_sub, kCFNumberLongLongType, &old_sub);
			}
			if (old_sub != want_sub) {
				CFNumberRef n_sub = CFNumberCreate(NULL, kCFNumberLongLongType, &want_sub);
				CFDictionarySetValue(ad, CFSTR("ArtworkDeviceSubType"), n_sub);
				CFRelease(n_sub);
				printf("mg_cell: CacheExtra[%s][ArtworkDeviceSubType]: %lld -> %lld\n", ARTWORK_TRAITS_KEY, old_sub, want_sub);
				changed = 1;
				artwork_changed = 1;
			}
			long long old_sc = -1, want_sc = 3;
			CFTypeRef cur_sc = CFDictionaryGetValue(ad, CFSTR("ArtworkDeviceScaleFactor"));
			if (cur_sc != NULL && CFGetTypeID(cur_sc) == CFNumberGetTypeID()) {
				CFNumberGetValue((CFNumberRef)cur_sc, kCFNumberLongLongType, &old_sc);
			}
			if (old_sc != want_sc) {
				CFNumberRef n_sc = CFNumberCreate(NULL, kCFNumberLongLongType, &want_sc);
				CFDictionarySetValue(ad, CFSTR("ArtworkDeviceScaleFactor"), n_sc);
				CFRelease(n_sc);
				printf("mg_cell: CacheExtra[%s][ArtworkDeviceScaleFactor]: %lld -> %lld\n", ARTWORK_TRAITS_KEY, old_sc, want_sc);
				changed = 1;
				artwork_changed = 1;
			}
		}
	}
	for (unsigned i = 0; i < sizeof(bool_keys) / sizeof(bool_keys[0]); i++) {
		CFStringRef k = CFStringCreateWithCString(NULL, bool_keys[i].hash, kCFStringEncodingUTF8);
		if (CFDictionaryGetValue(extra, k) != kCFBooleanTrue) {
			CFDictionarySetValue(extra, k, kCFBooleanTrue);
			printf("mg_cell: %s -> true in MobileGestalt CacheExtra\n", bool_keys[i].name);
			changed = 1;
		}
		CFRelease(k);
	}
	for (unsigned i = 0; i < sizeof(str_keys) / sizeof(str_keys[0]); i++) {
		CFStringRef k = CFStringCreateWithCString(NULL, str_keys[i].hash, kCFStringEncodingUTF8);
		CFStringRef v = CFStringCreateWithCString(NULL, str_keys[i].val, kCFStringEncodingUTF8);
		CFTypeRef cur = CFDictionaryGetValue(extra, k);
		if (cur == NULL || CFGetTypeID(cur) != CFStringGetTypeID() || !CFEqual(cur, v)) {
			CFDictionarySetValue(extra, k, v);
			printf("mg_cell: %s -> %s in MobileGestalt CacheExtra\n", str_keys[i].name, str_keys[i].val);
			changed = 1;
		}
		CFRelease(v);
		CFRelease(k);
	}
	for (unsigned i = 0; i < sizeof(int_keys) / sizeof(int_keys[0]); i++) {
		CFStringRef k = CFStringCreateWithCString(NULL, int_keys[i].hash, kCFStringEncodingUTF8);
		int32_t vnum = int_keys[i].val;
		CFNumberRef v = CFNumberCreate(NULL, kCFNumberSInt32Type, &vnum);
		CFTypeRef cur = CFDictionaryGetValue(extra, k);
		if (cur == NULL || CFGetTypeID(cur) != CFNumberGetTypeID() || !CFEqual(cur, v)) {
			CFDictionarySetValue(extra, k, v);
			printf("mg_cell: %s -> %d in MobileGestalt CacheExtra\n", int_keys[i].name, (int)vnum);
			changed = 1;
		}
		CFRelease(v);
		CFRelease(k);
	}

	int rc = 0;
	if (changed) {
		rc = save_cache(cache);
		sync();
		printf("mg_cell: MobileGestalt D83AP + dual-SIM cache updated (rc=%d, artwork_changed=%d)\n", rc, artwork_changed);
	} else {
		printf("mg_cell: MobileGestalt D83AP + dual-SIM CacheExtra already up to date\n");
	}
	CFRelease(cache);
	log_mg_val("ProductType", CFSTR("ProductType"));
	log_mg_val("ModelNumber", CFSTR("ModelNumber"));
	log_mg_val("main-screen-width", CFSTR("main-screen-width"));
	log_mg_val("main-screen-height", CFSTR("main-screen-height"));
	log_mg_val("main-screen-scale", CFSTR("main-screen-scale"));
	log_mg_val("main-screen-pitch", CFSTR("main-screen-pitch"));
	log_mg_val("main-screen-class", CFSTR("main-screen-class"));
	log_mg_val("ArtworkDeviceSubType", CFSTR("ArtworkDeviceSubType"));
	log_mg_val("DeviceSupportsDynamicIsland", CFSTR("DeviceSupportsDynamicIsland"));
	if (rc == 0 && artwork_changed) {
		sleep(2);
		respring_once();
	}
	return rc;
}
