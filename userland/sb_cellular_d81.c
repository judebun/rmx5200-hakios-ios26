/*
 * D81 Dual-SIM status bar cellular publisher (libhakios-sbcell.dylib for iOS 26.6.2 / 23G90).
 * Publishes both "cellularEntry" (SIM 1) and "secondaryCellularEntry" (SIM 2 when kern.hakios.cellular_sim2_present == 1)
 * via STStatusBarOverridesStatusDomainPublisher.
 */
#include <Block.h>
#include <dispatch/dispatch.h>
#include <fcntl.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <sys/sysctl.h>
#include <unistd.h>
#include <CoreFoundation/CoreFoundation.h>

static void
sc_say(const char *format, ...)
{
	static int said;
	char line[300];
	int n = snprintf(line, sizeof(line), "statusbar: cellular: ");
	va_list ap;

	if (said++ > 60) {
		return;
	}
	va_start(ap, format);
	n += vsnprintf(line + n, sizeof(line) - (size_t)n, format, ap);
	va_end(ap);
	if (n > (int)sizeof(line) - 2) {
		n = sizeof(line) - 2;
	}
	line[n++] = '\n';
	int fd = open("/dev/console", O_WRONLY | O_NOCTTY | O_NONBLOCK);
	if (fd >= 0) {
		write(fd, line, (size_t)n);
		close(fd);
	}
}

static int
kint(const char *name)
{
	int v = 0;
	size_t n = sizeof(v);

	return sysctlbyname(name, &v, &n, NULL, 0) == 0 ? v : 0;
}

static void
kstring(const char *name, char *buf, size_t size)
{
	size_t n = size - 1;

	memset(buf, 0, size);
	if (sysctlbyname(name, buf, &n, NULL, 0) != 0) {
		buf[0] = 0;
	}
}

typedef id (*entry_fn)(Class, SEL, long long, id, id, id, BOOL, BOOL, BOOL, BOOL, BOOL, long long, BOOL, long long, long long,
    BOOL);
typedef id (*wifi_entry_fn)(Class, SEL, long long, long long, BOOL, long long, long long, BOOL);

static id publisher;
static char last_published[256];

static void
cellular_look(void)
{
	Class pub_cls = objc_getClass("STStatusBarOverridesStatusDomainPublisher");
	Class entry_cls = objc_getClass("STStatusBarDataCellularEntry");
	Class wifi_cls = objc_getClass("STStatusBarDataWifiEntry");
	SEL make = sel_registerName("entryWithType:stringValue:crossfadeStringValue:badgeStringValue:wifiCalling:callForwarding:"
	    "showsSOSWhenDisabled:sosAvailable:isBootstrapCellular:status:lowDataMode:rawValue:displayValue:displayRawValue:");
	SEL make_wifi = sel_registerName("entryWithType:status:lowDataMode:rawValue:displayValue:displayRawValue:");
	char op[128], key[256];
	id name = nil, entry = nil, entry2 = nil, wifi_entry = nil;

	if (pub_cls == Nil || entry_cls == Nil || !class_respondsToSelector(object_getClass((id)entry_cls), make)) {
		static bool told;

		if (!told) {
			told = true;
			sc_say("no overrides publisher (%p) or cellular entry (%p): nothing published", pub_cls, entry_cls);
		}
		return;
	}
	int wifi_conn = kint("kern.hakios.wifi_connected");
	int wifi_rssi = kint("kern.hakios.wifi_rssi");
	int wifi_bars = !wifi_conn ? 0 : (wifi_rssi >= -60 ? 3 : wifi_rssi >= -75 ? 2 : 1);
	if (kint("kern.hakios.cellular_up") == 0 && !wifi_conn) {
		return;
	}
	int registered = kint("kern.hakios.cellular_registered"), bars = kint("kern.hakios.cellular_bars");
	int radio = kint("kern.hakios.cellular_radio"), dbm = kint("kern.hakios.cellular_dbm");
	int sim2 = kint("kern.hakios.cellular_sim2_present");
	int reg2 = kint("kern.hakios.cellular_sim2_registered"), bars2 = kint("kern.hakios.cellular_sim2_bars");
	int radio2 = kint("kern.hakios.cellular_sim2_radio"), dbm2 = kint("kern.hakios.cellular_sim2_dbm");
	int data_sim = kint("kern.hakios.cellular_data_sim");
	if (data_sim != 2) data_sim = 1;
	long long type1 = radio == 12 ? 10 : radio == 8 ? 6 : radio == 5 ? 4 : radio == 4 ? 3 : 6;
	long long type2 = radio2 == 12 ? 10 : radio2 == 8 ? 6 : radio2 == 5 ? 4 : radio2 == 4 ? 3 : 6;
	long long status1 = registered ? 5 : 3;
	long long status2 = reg2 ? 5 : 3;
	char op2[128];

	kstring("kern.hakios.cellular_operator", op, sizeof(op));
	kstring("kern.hakios.cellular_sim2_operator", op2, sizeof(op2));
	bars = bars < 0 ? 0 : bars > 4 ? 4 : bars;
	bars2 = bars2 < 0 ? 0 : bars2 > 4 ? 4 : bars2;
	snprintf(key, sizeof(key), "%d %d %lld %d %d %d %lld %d %d %d %s|%s",
	    registered, bars, type1, sim2 ? 1 : 0, reg2, bars2, type2, data_sim, wifi_conn, wifi_bars, op, op2);
	if (strcmp(key, last_published) == 0) {
		return;
	}
	if (publisher == nil) {
		publisher = ((id (*)(id, SEL))objc_msgSend)(((id (*)(Class, SEL))objc_msgSend)(pub_cls, sel_registerName("alloc")),
		    sel_registerName("init"));
		sc_say("overrides publisher made: %p", publisher);
		if (publisher == nil) {
			return;
		}
	}
	if (registered && op[0] != 0) {
		name = (id)CFStringCreateWithCString(kCFAllocatorDefault, op, kCFStringEncodingUTF8);
	}
	id name2 = nil;
	if (reg2 && op2[0] != 0) {
		name2 = (id)CFStringCreateWithCString(kCFAllocatorDefault, op2, kCFStringEncodingUTF8);
	}
	id badge1 = sim2 ? (id)CFSTR("1") : nil;
	long long show_type1 = (sim2 && data_sim == 2) ? 0 : type1;
	long long show_type2 = (sim2 && data_sim == 2) ? type2 : 0;
	entry = ((entry_fn)objc_msgSend)(entry_cls, make, show_type1, name, nil, badge1, NO, NO, NO, NO, NO, status1, NO, (long long)dbm,
	    (long long)bars, NO);
	if (sim2) {
		entry2 = ((entry_fn)objc_msgSend)(entry_cls, make, show_type2, name2, nil, (id)CFSTR("2"), NO, NO, NO, NO, NO, status2, NO,
		    (long long)dbm2, (long long)bars2, NO);
	}
	if (wifi_conn && wifi_cls != Nil && class_respondsToSelector(object_getClass((id)wifi_cls), make_wifi)) {
		wifi_entry = ((wifi_entry_fn)objc_msgSend)(wifi_cls, make_wifi, 0LL, 5LL, NO, (long long)wifi_rssi,
		    (long long)wifi_bars, NO);
	}
	if (name != nil) {
		CFRelease((CFTypeRef)name);
	}
	if (name2 != nil) {
		CFRelease((CFTypeRef)name2);
	}
	if (entry == nil) {
		sc_say("no entry made");
		return;
	}
	((id (*)(id, SEL))objc_msgSend)(entry, sel_registerName("retain"));
	if (entry2 != nil) {
		((id (*)(id, SEL))objc_msgSend)(entry2, sel_registerName("retain"));
	}
	if (wifi_entry != nil) {
		((id (*)(id, SEL))objc_msgSend)(wifi_entry, sel_registerName("retain"));
	}
	strlcpy(last_published, key, sizeof(last_published));
	void (^update)(id) = Block_copy(^(id data) {
		SEL set = sel_registerName("setEntry:forKey:");

		if (data != nil && class_respondsToSelector(object_getClass(data), set)) {
			((void (*)(id, SEL, id, id))objc_msgSend)(data, set, entry, (id)CFSTR("cellularEntry"));
			if (entry2 != nil) {
				((void (*)(id, SEL, id, id))objc_msgSend)(data, set, entry2, (id)CFSTR("secondaryCellularEntry"));
			}
			((void (*)(id, SEL, id, id))objc_msgSend)(data, set, wifi_entry, (id)CFSTR("wifiEntry"));
		}
		((void (*)(id, SEL))objc_msgSend)(entry, sel_registerName("release"));
		if (entry2 != nil) {
			((void (*)(id, SEL))objc_msgSend)(entry2, sel_registerName("release"));
		}
		if (wifi_entry != nil) {
			((void (*)(id, SEL))objc_msgSend)(wifi_entry, sel_registerName("release"));
		}
	});
	((void (*)(id, SEL, id))objc_msgSend)(publisher, sel_registerName("updateDataWithBlock:"), (id)(void *)update);
	sc_say("published %s, %d bars, sim2=%d (reg2=%d bars2=%d dbm2=%d), data_sim=%d, wifi=%d(%d/%ddBm), %s (radio %d, %d dBm)",
	    registered ? "registered" : "searching", bars, sim2 ? 1 : 0, reg2, bars2, dbm2, data_sim,
	    wifi_conn, wifi_bars, wifi_rssi, op[0] ? op : "(no name)", radio, dbm);
}

/* ---- D84 r16 screenshot fix: bypass "Device has not gone through Buddy" in SSScreenCaptureAbilityCheck ---- */
static BOOL
ss_able_yes(id self, SEL _cmd)
{
	(void)self;
	(void)_cmd;
	return YES;
}

static id
ss_reason_nil(id self, SEL _cmd)
{
	(void)self;
	(void)_cmd;
	return nil;
}

static void
ss_fix_install(void)
{
	Class c = objc_getClass("SSScreenCaptureAbilityCheck");
	bool h1 = false, h2 = false;
	if (c != Nil) {
		Method m1 = class_getInstanceMethod(c, sel_registerName("isAbleToTakeScreenshots"));
		Method m2 = class_getInstanceMethod(c, sel_registerName("reasonForNotBeingAbleToTakeScreenshots"));
		if (m1 != NULL) {
			method_setImplementation(m1, (IMP)ss_able_yes);
			h1 = true;
		}
		if (m2 != NULL) {
			method_setImplementation(m2, (IMP)ss_reason_nil);
			h2 = true;
		}
	}
	/* Also mark com.apple.purplebuddy SetupDone so ScreenshotServicesService & other services see Buddy complete */
	CFStringRef buddy = CFSTR("com.apple.purplebuddy");
	CFPreferencesSetAppValue(CFSTR("SetupDone"), kCFBooleanTrue, buddy);
	CFPreferencesSetAppValue(CFSTR("SetupFinishedAllSteps"), kCFBooleanTrue, buddy);
	CFPreferencesAppSynchronize(buddy);
	sc_say("screenshot-fix: SSScreenCaptureAbilityCheck patched (able=%d reason=%d, purplebuddy SetupDone=1)", h1, h2);
}

__attribute__((constructor))
static void
hakios_sb_cellular_init(void)
{
	static dispatch_source_t timer;

	if (strcmp(getprogname(), "SpringBoard") != 0) {
		return;
	}
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 4 * (int64_t)NSEC_PER_SEC), dispatch_get_main_queue(), ^{
		ss_fix_install();
	});
	timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
	dispatch_source_set_timer(timer, dispatch_time(DISPATCH_TIME_NOW, 10 * (int64_t)NSEC_PER_SEC), 5 * NSEC_PER_SEC,
	    NSEC_PER_SEC);
	dispatch_source_set_event_handler(timer, ^{
		cellular_look();
	});
	dispatch_resume(timer);
	sc_say("built in (libhakios-sbcell d81 dual-SIM): signal, carrier and network type from the kernel's modem, every 5 s");
}
