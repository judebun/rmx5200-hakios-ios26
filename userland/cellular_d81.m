/*
 * Cellular in Settings and Control Center, built into the system (2026-11-24): libhakios-cellular.dylib, put into SpringBoard
 * and Settings (Preferences) by the kernel (etc/inject.conf). It is Enable Cellular 2.7 (com.ioshyper.cellular,
 * ~/port/tweaks27/EnableCellular/Tweak.x) unchanged but for two things: its Logos %ctor is a plain constructor, and
 * ElleKit's MSHookMessageEx is the ObjC runtime's (below: the method replaced on the class itself, added there first when it
 * is only inherited -- what MSHookMessageEx does). The user called Control Center's button done (green, its bars from the
 * kernel), so the package left the tweak list (tweaks-built-in: an installed com.ioshyper.cellular is removed at boot).
 * Compiled without ARC, as the tweak was.
 */
/*
 * Enable Cellular (com.ioshyper.cellular, 2026-11-15, todo #13). This phone's modem works under our kernel (mobile data through
 * en1, bsd/dev/hakios.cell.c) but iOS's own telephony stack -- CommCenter, Apple's baseband -- does not run, so Settings hides
 * its Cellular and Personal Hotspot rows. The plan: show Apple's own rows and panes, and feed them our kernel's data.
 *
 * 1.0 probed (logs/cell-probe-1.0.txt): the root list has no isTelephonyDevice / shouldShowTethering; the rows come from
 * PreferencesUI.framework/Settings.plist with requiredCapabilities ["cellular-data"] (CELLULAR, bundle SettingsCellular) and
 * ["personal-hotspot", "cellular-data"] (PERSONAL_HOTSPOT, bundle WirelessModemSettings).
 *
 * 1.1, in Settings only (lines "hakios-cell: ..." on /dev/console):
 *  - the rows: Preferences.framework checks requiredCapabilities through PSCapabilityManager. Its three checks --
 *    -capabilityBoolAnswer:, -capabilityAnswer:, -hasCapabilities: -- answer YES for the keys in `ours` and ask the original
 *    for everything else. Each key asked is logged once. Hooked only when the method's type encoding is the expected one.
 *  - the panes: a few of the methods Apple's Cellular / Hotspot code decides with are wrapped and their answers logged
 *    (first 6 calls each), not changed -- the input for 1.2, which feeds them the kernel's data.
 * 1.1 on the phone: both rows pass their capability check; Cellular shows but its pane is empty (PSSimStatusCache
 * subscriptionContexts nil -> shouldShowNoSIMsOrActivatePlansUI YES -> 0 specifiers); Hotspot stays hidden by a later check.
 * 1.2: a stand-in for CommCenter in CoreTelephonyClient's proxies (below): a subscription in slot 1, every other request
 * passed on and logged.
 * 1.2 on the phone: the subscription reached the pane, which then asked getSIMStatus:completion: and still showed no SIM
 * (isSimPresent=NO). 1.3: SIM present and good, in use and valid; getSIMStatus answered Ready; shouldShowTethering found.
 * 1.3 on the phone: both rows and panes show; Hotspot's pane is right. 1.4 (user): Settings was white 2-3 s at launch (the
 * class scan) -> direct hook; the per-app CELLULAR DATA section spun forever -> not built; data switch from the kernel.
 * No MobileGestalt C hooks: MGGetBoolAnswer / MGCopyAnswer are short stubs on iOS 16 and patching them can break the code
 * after them.
 */
#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <objc/runtime.h>
#import <objc/message.h>
#import <mach-o/dyld.h>
#include <objc/runtime.h>
#include <notify.h>

static void
MSHookMessageEx(Class cls, SEL sel, IMP mine, IMP *orig)
{
	Method m = cls != Nil ? class_getInstanceMethod(cls, sel) : NULL;
	IMP old;

	if (m == NULL) {
		return;
	}
	old = method_getImplementation(m);
	if (!class_addMethod(cls, sel, mine, method_getTypeEncoding(m))) {
		old = method_setImplementation(class_getInstanceMethod(cls, sel), mine);
	}
	if (orig != NULL) {
		*orig = old;
	}
}
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <dlfcn.h>
#if __has_include(<ptrauth.h>)
#include <ptrauth.h>
#endif
#include <stdarg.h>
#include <string.h>
#include <unistd.h>

static int said;

static void
say(const char *format, ...)
{
	char line[400];
	int n = snprintf(line, sizeof(line), "hakios-cell: %s[%d]: ", getprogname(), getpid());
	va_list ap;

	if (said++ > 8000) {    /* (12-01: 2500 -> 8000, answers logged on change for as long as Settings is open) */
		return;
	}
	va_start(ap, format);
	n += vsnprintf(line + n, sizeof(line) - (size_t)n, format, ap);
	va_end(ap);
	if (n > (int)sizeof(line) - 2) n = sizeof(line) - 2;
	line[n++] = '\n';
	int fd = open("/dev/console", O_WRONLY | O_NOCTTY | O_NONBLOCK);
	if (fd >= 0) {
		write(fd, line, (size_t)n);
		close(fd);
	}
}

/* ---- the rows: PSCapabilityManager ---- */

static NSSet *ours;          /* the capabilities this phone has but MobileGestalt does not say */
static NSMutableSet *asked;  /* keys already logged */

static void
note(NSString *key, const char *how, BOOL answer)
{
	if (![key isKindOfClass:[NSString class]]) return;
	@synchronized (asked) {
		if ([asked containsObject:key]) return;
		[asked addObject:key];
	}
	say("capability %s %s -> %s%s", key.UTF8String, how, answer ? "YES" : "NO", [ours containsObject:key] ? " (ours)" : "");
}

static BOOL (*orig_bool_answer)(id, SEL, id);
static BOOL
my_bool_answer(id self, SEL _cmd, id key)
{
	if ([ours containsObject:key]) {
		note(key, "bool", YES);
		return YES;
	}
	BOOL answer = orig_bool_answer(self, _cmd, key);
	note(key, "bool", answer);
	return answer;
}

static id (*orig_answer)(id, SEL, id);
static id
my_answer(id self, SEL _cmd, id key)
{
	if ([ours containsObject:key]) {
		note(key, "answer", YES);
		return @YES;
	}
	id answer = orig_answer(self, _cmd, key);
	note(key, "answer", answer != nil && (![answer respondsToSelector:@selector(boolValue)] || [answer boolValue]));
	return answer;
}

/* 1.3: the Hotspot row passes its capability check and still stays hidden. PreferencesUI sends shouldShowTethering
 * and isTetheringEnabled, which PSUIPrefsListController itself does not have: find every class that defines them
 * (not inherited), say which, and answer YES to shouldShowTethering there. Once, when the root list asks about
 * personal-hotspot. */
static BOOL ret_yes(id self, SEL _cmd) { return YES; }
static BOOL ret_no(id self, SEL _cmd) { return NO; }
/* 1.4: 1.3's scan of all 77096 classes found it on PSSystemConfigurationDynamicStoreNETRBWatcher (Preferences.framework)
 * -- and cost Settings 2-3 s of white screen at launch. Hooked there directly now (try_hooks). */
static void
noop_arg(id self, SEL _cmd, id arg)
{
}

/* kern.hakios.cellular_data: 1 while the kernel's data session is up (bsd/dev/hakios.mpss.c) */
static BOOL
kernel_data_up(void)
{
	int v = 0;
	size_t n = sizeof(v);

	return sysctlbyname("kern.hakios.cellular_data", &v, &n, NULL, 0) == 0 && v != 0;
}

/*
 * (2026-12-15, a tester: airplane mode left the phone ringing, and the Cellular Data switch did not turn mobile data off --
 * both switches were display-only) kern.hakios.cellular_mode (drivers/board/mpss.c): what iOS's switches ask of the modem,
 * bit 0 mobile data off, bit 1 airplane mode; the kernel's modem thread carries it out (data session stopped; modem in low
 * power). Set here by the Cellular Data switches (Settings, Control Center) and by airplane mode (RadiosPreferences, which
 * Settings' and Control Center's airplane switches set; SpringBoard also follows iOS's own setting when it changes and when it
 * starts, so a restart with airplane mode on stays in airplane mode). Mobile data off is kept by SpringBoard in a file and
 * given back to the kernel when SpringBoard starts (data_off_keep, data_off_restore; the kernel itself starts at 0).
 */
#define MODE_DATA_OFF   1
#define MODE_AIRPLANE   2

static int
kernel_mode(void)
{
	int v = 0;
	size_t n = sizeof(v);

	return sysctlbyname("kern.hakios.cellular_mode", &v, &n, NULL, 0) == 0 ? v : 0;
}

static void
kernel_mode_set(int bit, BOOL on, const char *why)
{
	int was = kernel_mode(), now = on ? (was | bit) : (was & ~bit);

	if (now == was) {
		say("%s: kern.hakios.cellular_mode stays %d", why, was);
		return;
	}
	if (sysctlbyname("kern.hakios.cellular_mode", NULL, NULL, &now, sizeof(now)) != 0) {
		say("%s: kern.hakios.cellular_mode %d -> %d NOT SET (%s)", why, was, now, strerror(errno));
	} else {
		say("%s: kern.hakios.cellular_mode %d -> %d (mobile data %s, airplane mode %s)", why, was, now,
		    (now & MODE_DATA_OFF) ? "off" : "on", (now & MODE_AIRPLANE) ? "on" : "off");
		/* (2026-12-15) the other process (Settings / SpringBoard) shows it again: Control Center's button, the status bar */
		notify_post("com.ioshyper.cellular.mode");
	}
}

/*
 * (2026-12-21, issue 7: mobile data turned off came back on after every restart) SpringBoard keeps the Cellular Data setting in
 * a file of its own and gives it back to the kernel when it starts. A change made in any process reaches SpringBoard as
 * com.ioshyper.cellular.mode (kernel_mode_set). Nothing is kept until the kept setting has been given back, so the start
 * itself (airplane mode followed, the kernel at 0) never overwrites it.
 */
#define DATA_OFF_FILE   @"/var/mobile/Library/Preferences/com.ioshyper.cellular.plist"
static BOOL data_off_restored;

static void
data_off_keep(void)
{
	BOOL off = (kernel_mode() & MODE_DATA_OFF) != 0;
	NSDictionary *was;

	if (!data_off_restored) {
		return;
	}
	was = [NSDictionary dictionaryWithContentsOfFile:DATA_OFF_FILE];
	if (was != nil && [[was objectForKey:@"MobileDataOff"] boolValue] == off) {
		return;
	}
	if ([@{ @"MobileDataOff": @(off) } writeToFile:DATA_OFF_FILE atomically:YES]) {
		say("mobile data %s: kept for the next start", off ? "off" : "on");
	} else {
		say("mobile data %s: NOT kept (%s could not be written)", off ? "off" : "on", DATA_OFF_FILE.UTF8String);
	}
}

static void
data_off_restore(void)
{
	NSDictionary *kept = [NSDictionary dictionaryWithContentsOfFile:DATA_OFF_FILE];

	if ([[kept objectForKey:@"MobileDataOff"] boolValue]) {
		kernel_mode_set(MODE_DATA_OFF, YES, "SpringBoard started: mobile data was off before the restart");
	} else {
		say("SpringBoard started: mobile data on (%s)", kept != nil ? "as kept" : "nothing kept yet");
	}
	data_off_restored = YES;
}

/* when a Cellular Data switch was turned on in this process: shown on for 30 s while the kernel starts the session again */
static CFAbsoluteTime data_on_asked;

/*
 * What the Cellular Data switches show. (2026-12-15, owner's test) the SETTING, as on an iPhone: on unless mobile data was
 * turned off (or airplane mode is on) -- not whether the session is up yet, which made Control Center's button stay off
 * after Settings turned mobile data back on (the session takes a few seconds, and the other process never asked again).
 */
static BOOL
data_switch_on(void)
{
	int mode = kernel_mode();

	(void)data_on_asked;
	(void)kernel_data_up;
	return (mode & (MODE_DATA_OFF | MODE_AIRPLANE)) == 0;
}

static void
data_switch_set(BOOL on, const char *how)
{
	if (on) {
		data_on_asked = CFAbsoluteTimeGetCurrent();
	}
	kernel_mode_set(MODE_DATA_OFF, !on, how);
}

static BOOL (*orig_data_enabled_cache)(id, SEL);
static BOOL
my_data_enabled_cache(id self, SEL _cmd)
{
	return data_switch_on();
}

static BOOL (*orig_data_enabled_list)(id, SEL);
static BOOL
my_data_enabled_list(id self, SEL _cmd)
{
	return data_switch_on();
}

/* An array of keys (strings) and dictionaries ({key: wanted value}): ours are dropped, the rest go to the original. */
static BOOL (*orig_has)(id, SEL, id);
static BOOL
my_has(id self, SEL _cmd, id caps)
{
	if (![caps isKindOfClass:[NSArray class]]) {
		return orig_has(self, _cmd, caps);
	}
	NSMutableArray *rest = [NSMutableArray array];
	BOOL dropped = NO;

	for (id c in (NSArray *)caps) {
		if ([ours containsObject:c]) {
			dropped = YES;
		} else {
			[rest addObject:c];
		}
	}
	if (!dropped) {
		return orig_has(self, _cmd, caps);
	}
	BOOL answer = rest.count == 0 ? YES : orig_has(self, _cmd, rest);
	say("hasCapabilities: %s -> %s", [[caps description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String,
	    answer ? "YES" : "NO");
	return answer;
}

static BOOL done_caps;

static void
hook_one(Class cls, const char *name, const char *want, IMP mine, IMP *orig)
{
	SEL sel = sel_registerName(name);
	Method m = class_getInstanceMethod(cls, sel);
	const char *types = m ? method_getTypeEncoding(m) : NULL;

	if (m == NULL) {
		say("-[%s %s] missing", class_getName(cls), name);
	} else if (types == NULL || strcmp(types, want) != 0) {
		say("-[%s %s] is %s, not %s: left alone", class_getName(cls), name, types ?: "?", want);
	} else {
		MSHookMessageEx(cls, sel, mine, orig);
		say("-[%s %s] hooked", class_getName(cls), name);
	}
}

static void
hook_caps(Class cls)
{
	hook_one(cls, "capabilityBoolAnswer:", "B24@0:8@16", (IMP)my_bool_answer, (IMP *)&orig_bool_answer);
	hook_one(cls, "capabilityAnswer:", "@24@0:8@16", (IMP)my_answer, (IMP *)&orig_answer);
	hook_one(cls, "hasCapabilities:", "B24@0:8@16", (IMP)my_has, (IMP *)&orig_has);
}

/* ---- the panes: log what Apple's code decides ---- */

enum kind { K_BOOL, K_OBJ, K_OBJ_ARG };

/* (12-01) logged: the first 6 calls, and after them every call whose answer is not the one before -- the rows go grey
 * in a Settings that has been open a while (a fresh launch has them right), so the first answers alone never showed it */
struct watch {
	const char *cls, *sel;
	enum kind kind;
	BOOL done;
	IMP orig;
	int calls;
	NSUInteger last;        /* the last answer: the BOOL, or the hash of its description */
	int changes;
};

static BOOL
should_say(struct watch *w, NSUInteger answer)
{
	BOOL first = w->calls++ < 6, changed = w->calls > 1 && answer != w->last;

	w->last = answer;
	if (changed && !first && w->changes++ < 200) {
		return YES;
	}
	return first;
}

/*
 * (2026-12-15) YES when the code at return address ra belongs to Settings' About page (AboutSettings.bundle):
 * the stand-ins below change what that page sees only, never the Cellular pane or anything else.
 */
static BOOL
from_about(void *ra)
{
	Dl_info info;

#if __has_feature(ptrauth_calls)
	ra = ptrauth_strip(ra, ptrauth_key_return_address);
#endif
	return dladdr(ra, &info) != 0 && info.dli_fname != NULL && strstr(info.dli_fname, "AboutSettings") != NULL;
}

static void hook_about_page(void);

static BOOL
sim2_present(void)
{
	int v = 0;
	size_t n = sizeof(v);
	if (sysctlbyname("kern.hakios.cellular_sim2_present", &v, &n, NULL, 0) == 0) {
		return v != 0;
	}
	return NO;
}

static int
kernel_data_sim(void)
{
	int v = 1;
	size_t n = sizeof(v);
	if (sysctlbyname("kern.hakios.cellular_data_sim", &v, &n, NULL, 0) == 0 && (v == 1 || v == 2)) {
		return v;
	}
	return 1;
}

static NSString *
kernel_string_for(const char *name, NSString *fallback)
{
	char buf[128];
	size_t n = sizeof(buf) - 1;
	memset(buf, 0, sizeof(buf));
	if (sysctlbyname(name, buf, &n, NULL, 0) == 0 && buf[0] != 0) {
		return [NSString stringWithUTF8String:buf] ?: fallback;
	}
	return fallback;
}

static id second_context(void);
static id the_context;
static id the_active;
static void set_typed(id obj, const char *ivar, NSString *key, id value);

static id
active_data_context(void)
{
	if (kernel_data_sim() == 2 && sim2_present() && second_context() != nil) {
		return second_context();
	}
	return the_context;
}

static void
kernel_data_sim_set(int sim, const char *why)
{
	if (sim != 1 && sim != 2) return;
	if (sim == 2 && !sim2_present()) return;
	int was = kernel_data_sim();
	if (sysctlbyname("kern.hakios.cellular_data_sim", NULL, NULL, &sim, sizeof(sim)) != 0) {
		say("%s: kern.hakios.cellular_data_sim %d -> %d NOT SET (%s)", why, was, sim, strerror(errno));
		return;
	}
	say("%s: kern.hakios.cellular_data_sim %d -> %d", why, was, sim);
	if (the_context != nil && [the_context respondsToSelector:@selector(setUserDataPreferred:)]) {
		@try { [the_context setValue:@(sim == 1) forKey:@"userDataPreferred"]; } @catch (NSException *e) {}
	}
	id ctx2 = second_context();
	if (ctx2 != nil && [ctx2 respondsToSelector:@selector(setUserDataPreferred:)]) {
		@try { [ctx2 setValue:@(sim == 2) forKey:@"userDataPreferred"]; } @catch (NSException *e) {}
	}
	if (the_active != nil) {
		id pref_ctx = (sim == 2 && ctx2 != nil) ? ctx2 : the_context;
		id uuid = (pref_ctx != nil && [pref_ctx respondsToSelector:@selector(uuid)]) ? [pref_ctx performSelector:@selector(uuid)] : nil;
		if ([uuid isKindOfClass:[NSUUID class]]) {
			set_typed(the_active, "_dataPreferred", @"dataPreferred", uuid);
		}
	}
	notify_post("com.ioshyper.cellular.mode");
	[[NSNotificationCenter defaultCenter] postNotificationName:@"PSUICellularPlanChanged" object:nil];
}

static int
kernel_voice_sim(void)
{
	int v = 1;
	size_t n = sizeof(v);
	if (sysctlbyname("kern.hakios.cellular_voice_sim", &v, &n, NULL, 0) == 0 && (v == 1 || v == 2)) {
		return v;
	}
	return 1;
}

static void
kernel_voice_sim_set(int sim, const char *why)
{
	if (sim != 1 && sim != 2) return;
	if (sim == 2 && !sim2_present()) return;
	int was = kernel_voice_sim();
	if (sysctlbyname("kern.hakios.cellular_voice_sim", NULL, NULL, &sim, sizeof(sim)) != 0) {
		say("%s: kern.hakios.cellular_voice_sim %d -> %d NOT SET (%s)", why, was, sim, strerror(errno));
		return;
	}
	say("%s: kern.hakios.cellular_voice_sim %d -> %d", why, was, sim);
	if (the_context != nil && [the_context respondsToSelector:@selector(setUserDefaultVoice:)]) {
		@try { [the_context setValue:@(sim == 1) forKey:@"userDefaultVoice"]; } @catch (NSException *e) {}
	}
	id ctx2 = second_context();
	if (ctx2 != nil && [ctx2 respondsToSelector:@selector(setUserDefaultVoice:)]) {
		@try { [ctx2 setValue:@(sim == 2) forKey:@"userDefaultVoice"]; } @catch (NSException *e) {}
	}
	notify_post("com.ioshyper.cellular.mode");
	[[NSNotificationCenter defaultCenter] postNotificationName:@"PSUICellularPlanChanged" object:nil];
}

/* the phone's second SIM line (slot 2): present when the modem reports a card in slot 2, else empty */
static id
second_context(void)
{
	static id ctx;
	static BOOL last_present;
	BOOL present = sim2_present();
	Class cls = objc_getClass("CTXPCServiceSubscriptionContext");

	if (ctx == nil && cls != Nil && [cls respondsToSelector:@selector(contextWithSlot:)]) {
		ctx = [((id (*)(id, SEL, long))objc_msgSend)(cls, @selector(contextWithSlot:), 2) retain];
		if ([ctx respondsToSelector:@selector(setLabelID:)]) {
			@try { [ctx setValue:@"hakios-sim-2" forKey:@"labelID"]; } @catch (NSException *e) {}
		}
		if ([ctx respondsToSelector:@selector(setLabel:)]) {
			@try { [ctx setValue:@"Secondary" forKey:@"label"]; } @catch (NSException *e) {}
		}
		last_present = !present; /* force update below */
	}
	if (ctx != nil) {
		if (present != last_present) {
			last_present = present;
			if ([ctx respondsToSelector:@selector(setIsSimPresent:)]) {
				((void (*)(id, SEL, BOOL))objc_msgSend)(ctx, @selector(setIsSimPresent:), present);
			}
			if ([ctx respondsToSelector:@selector(setIsSimGood:)]) {
				((void (*)(id, SEL, BOOL))objc_msgSend)(ctx, @selector(setIsSimGood:), present);
			}
		}
		if (present) {
			int dsim = kernel_data_sim();
			int vsim = kernel_voice_sim();
			if ([ctx respondsToSelector:@selector(setUserDataPreferred:)]) {
				@try { [ctx setValue:@(dsim == 2) forKey:@"userDataPreferred"]; } @catch (NSException *e) {}
			}
			if ([ctx respondsToSelector:@selector(setUserDefaultVoice:)]) {
				@try { [ctx setValue:@(vsim == 2) forKey:@"userDefaultVoice"]; } @catch (NSException *e) {}
			}
			NSString *num2 = kernel_string_for("kern.hakios.cellular_sim2_number", nil);
			if (num2.length > 0 && [ctx respondsToSelector:@selector(setPhoneNumber:)]) {
				@try { [ctx setValue:num2 forKey:@"phoneNumber"]; } @catch (NSException *e) {}
			}
		}
	}
	return ctx;
}

static BOOL
is_slot2_ctx(id ctx)
{
	if (ctx == nil) return NO;
	if (ctx == second_context()) return YES;
	if ([ctx respondsToSelector:@selector(slotID)]) {
		return ((long (*)(id, SEL))objc_msgSend)(ctx, @selector(slotID)) == 2;
	}
	return NO;
}

static struct watch watches[] = {
	{ "PSUIPrefsListController", "cellularDataStatusForSpecifier:", K_OBJ_ARG },
	{ "PSUIPrefsListController", "getTetheringStatus:", K_OBJ_ARG },
	{ "PSUICellularController", "specifiers", K_OBJ },
	{ "PSUICellularController", "isCellularDisabled", K_BOOL },
	{ "PSUICellularController", "shouldShowNoSIMsOrActivatePlansUI", K_BOOL },
	{ "PSUICellularController", "shouldShowDataPlans", K_BOOL },
	{ "PSUICellularController", "showDataPlanOnly", K_BOOL },
	{ "PSUICellularController", "createPersonalHotspotSpecifier", K_OBJ },
	{ "PSUICellularController", "_deadTelephonySpecifiers", K_OBJ },
	{ "PSUICoreTelephonyDataCache", "isAirplaneModeEnabled", K_BOOL },
	{ "PSSimStatusCache", "isDualSimCapable", K_BOOL },
	{ "PSSimStatusCache", "subscriptionInfo", K_OBJ },
	{ "PSSimStatusCache", "subscriptionContexts", K_OBJ },
	{ "PSSimStatusCache", "isAnySimPresent", K_BOOL },
	{ "WirelessModemController", "specifiers", K_OBJ },
};
#define NWATCH (sizeof(watches) / sizeof(watches[0]))

static struct watch *
find_watch(id self, SEL _cmd)
{
	for (unsigned i = 0; i < NWATCH; i++) {
		struct watch *w = &watches[i];
		if (w->done && w->orig != NULL && sel_isEqual(sel_registerName(w->sel), _cmd) &&
		    [self isKindOfClass:objc_getClass(w->cls)]) {
			return w;
		}
	}
	return NULL;
}

static NSString *
describe(id o)
{
	if (o == nil) return @"nil";
	if ([o isKindOfClass:[NSArray class]]) {
		NSMutableArray *ids = [NSMutableArray array];
		for (id e in (NSArray *)o) {
			id ident = [e respondsToSelector:@selector(identifier)] ? [e performSelector:@selector(identifier)] : nil;
			[ids addObject:ident ? [ident description] : NSStringFromClass([e class])];
		}
		return [NSString stringWithFormat:@"%lu: %@", (unsigned long)[(NSArray *)o count], [ids componentsJoinedByString:@","]];
	}
	return [[o description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "];
}

static BOOL
w_bool(id self, SEL _cmd)
{
	struct watch *w = find_watch(self, _cmd);
	BOOL r = w ? ((BOOL (*)(id, SEL))w->orig)(self, _cmd) : NO;
	if (w != NULL && strcmp(w->sel, "isDualSimCapable") == 0) {
		if (!r) {
			r = YES;
			if (should_say(w, 2)) say("-[%s %s] -> YES (forced dual-SIM, call %d)", w->cls, w->sel, w->calls);
			return r;
		}
	}
	if (w && should_say(w, r ? 1 : 0)) say("-[%s %s] -> %s (call %d)", w->cls, w->sel, r ? "YES" : "NO", w->calls);
	return r;
}

static id
w_obj(id self, SEL _cmd)
{
	struct watch *w = find_watch(self, _cmd);
	id r = w ? ((id (*)(id, SEL))w->orig)(self, _cmd) : nil;
	if (w) {
		NSString *d = describe(r);
		if (should_say(w, d.hash)) say("-[%s %s] -> %.300s (call %d)", w->cls, w->sel, d.UTF8String, w->calls);
	}
	/* expose second SIM line to Cellular pane (when SIM 2 present) and About page */
	if (w != NULL && [r isKindOfClass:[NSArray class]] && [(NSArray *)r count] == 1 && strcmp(w->sel, "subscriptionContexts") == 0 &&
	    (sim2_present() || from_about(__builtin_return_address(0))) && second_context() != nil) {
		static int said;

		if (from_about(__builtin_return_address(0))) {
			hook_about_page();      /* the About page's class is loaded by now: its hook goes in before its SIM count */
		}
		if (said++ < 4) say("dual-SIM: added slot 2 to subscriptionContexts (sim2_present=%d)", sim2_present() ? 1 : 0);
		r = [(NSArray *)r arrayByAddingObject:second_context()];
	}
	return r;
}

static id
w_obj_arg(id self, SEL _cmd, id arg)
{
	struct watch *w = find_watch(self, _cmd);
	id r = w ? ((id (*)(id, SEL, id))w->orig)(self, _cmd, arg) : nil;
	if (w) {
		NSString *d = describe(r);
		if (should_say(w, d.hash)) say("-[%s %s] -> %.300s (call %d)", w->cls, w->sel, d.UTF8String, w->calls);
	}
	return r;
}

static void
hook_watches(void)
{
	static const char *const want[] = { [K_BOOL] = "B16@0:8", [K_OBJ] = "@16@0:8", [K_OBJ_ARG] = "@24@0:8@16" };
	static const IMP mine[] = { [K_BOOL] = (IMP)w_bool, [K_OBJ] = (IMP)w_obj, [K_OBJ_ARG] = (IMP)w_obj_arg };

	for (unsigned i = 0; i < NWATCH; i++) {
		struct watch *w = &watches[i];
		Class cls;

		if (w->done || (cls = objc_getClass(w->cls)) == Nil) continue;
		w->done = YES;
		/* only a method the class itself has (not inherited): the hook goes on the class that defines it */
		SEL sel = sel_registerName(w->sel);
		Method m = NULL;
		unsigned count = 0;
		Method *list = class_copyMethodList(cls, &count);
		for (unsigned k = 0; k < count; k++) {
			if (sel_isEqual(method_getName(list[k]), sel)) m = list[k];
		}
		free(list);
		if (m == NULL) {
			say("watch -[%s %s] missing", w->cls, w->sel);
		} else if (strcmp(method_getTypeEncoding(m) ?: "", want[w->kind]) != 0) {
			say("watch -[%s %s] is %s: left alone", w->cls, w->sel, method_getTypeEncoding(m) ?: "?");
		} else {
			MSHookMessageEx(cls, sel, mine[w->kind], &w->orig);
		}
	}
}

/* ---- 1.2: a stand-in for CommCenter inside CoreTelephonyClient ----
 *
 * Every request CoreTelephonyClient makes goes through an NSXPC proxy to CommCenter, which does not run here, so
 * each one ends in its error handler and the panes see no SIM. The proxy getters below are wrapped: requests we can
 * answer are answered here (a subscription in slot 1), every other one goes on to the real proxy as before and is
 * logged once -- the list of what the panes ask for. */

static id the_context;       /* CTXPCServiceSubscriptionContext, slot 1 */
static id the_info;          /* CTXPCServiceSubscriptionInfo holding it */
static NSMutableSet *ct_seen;

/* Every method (instance and class) of cls with its types, and its instance variables. */
static void
list_methods(Class cls, const char *unused)
{
	for (int meta = 0; meta < 2; meta++) {
		unsigned count = 0;
		Method *methods = class_copyMethodList(meta ? object_getClass(cls) : cls, &count);

		for (unsigned i = 0; i < count; i++) {
			say("%c[%s %s] %s", meta ? '+' : '-', class_getName(cls), sel_getName(method_getName(methods[i])),
			    method_getTypeEncoding(methods[i]) ?: "?");
		}
		free(methods);
	}
	unsigned nivars = 0;
	Ivar *ivars = class_copyIvarList(cls, &nivars);
	for (unsigned i = 0; i < nivars; i++) {
		say("  ivar %s.%s %s", class_getName(cls), ivar_getName(ivars[i]), ivar_getTypeEncoding(ivars[i]) ?: "?");
	}
	free(ivars);
}

/* list_methods() for classes that only show up later (CoreTelephony's), once each */
static void
list_once(const char *name)
{
	static NSMutableSet *done;
	Class cls = objc_getClass(name);

	if (done == nil) done = [[NSMutableSet alloc] init];
	if (cls == Nil || [done containsObject:@(name)]) return;
	[done addObject:@(name)];
	say("== %s (superclass %s)", name, class_getName(class_getSuperclass(cls)));
	list_methods(cls, NULL);
}

static void
kvc_try(id obj, NSString *key, id value)
{
	static int logged;
	@try {
		[obj setValue:value forKey:key];
		if (logged < 12) {
			logged++;
			say("  %s.%s set", object_getClassName(obj), key.UTF8String);
		}
	} @catch (NSException *e) {
		say("  %s.%s: %s", object_getClassName(obj), key.UTF8String, e.name.UTF8String);
	}
}

/*
 * (12-01, all54) -[CoreTelephonyClient getActiveContexts:] answered too: Settings asks it at launch, it went to CommCenter
 * (not running) and ended in error 4099 -- Settings then knew of no active SIM, and the next refresh of its main list drew
 * Cellular and Personal Hotspot disabled (dimmed, not tappable) until Settings was started again. The answer: a CTXPCContexts
 * with our one subscription (CTXPCContextInfo: the context's UUID, slot 1), preferred for voice and data. Each property is
 * set only when its instance variable's type is the one given (an NSUUID, the info, an array), else left out and logged.
 */
static id the_active;        /* CTXPCContexts */

static void
set_typed(id obj, const char *ivar_name, NSString *key, id value)
{
	Ivar iv = class_getInstanceVariable(object_getClass(obj), ivar_name);
	const char *type = iv != NULL ? ivar_getTypeEncoding(iv) : NULL;
	const char *want = [value isKindOfClass:[NSUUID class]] ? "NSUUID" :
	    [value isKindOfClass:[NSArray class]] ? "NSArray" :
	    [value isKindOfClass:[NSString class]] ? "NSString" :
	    [value isKindOfClass:[NSNumber class]] ? "NSNumber" :
	    object_getClassName(value);

	if (type == NULL || strstr(type, want) == NULL) {
		say("  %s.%s is %s, not %s: left out", object_getClassName(obj), ivar_name, type ?: "missing", want);
		return;
	}
	kvc_try(obj, key, value);
}

static void
make_active_contexts(void)
{
	Class cx = objc_getClass("CTXPCContexts"), ci = objc_getClass("CTXPCContextInfo");
	SEL init3 = sel_registerName("initWithUUID:andAccountID:andSlot:");

	if (the_active != nil || cx == Nil || ci == Nil || the_context == nil) return;
	list_once("CTXPCContexts");
	list_once("CTXPCContextInfo");
	id uuid = [the_context respondsToSelector:@selector(uuid)] ? [the_context performSelector:@selector(uuid)] : nil;
	if (![uuid isKindOfClass:[NSUUID class]] || ![ci instancesRespondToSelector:init3]) {
		say("active contexts: no UUID or no initializer: not answered");
		return;
	}
	id info = ((id (*)(id, SEL, id, id, long))objc_msgSend)([ci alloc], init3, uuid, @"hakios-sim-1", 1);
	if (info == nil) return;
	if ([info respondsToSelector:@selector(setLabelID:)]) kvc_try(info, @"labelID", @"hakios-sim-1");
	if ([info respondsToSelector:@selector(setLabel:)]) kvc_try(info, @"label", @"Primary");
	NSMutableArray *infos = [NSMutableArray arrayWithObject:info];
	id ctx2 = sim2_present() ? second_context() : nil;
	id uuid2 = (ctx2 != nil && [ctx2 respondsToSelector:@selector(uuid)]) ? [ctx2 performSelector:@selector(uuid)] : nil;
	if ([uuid2 isKindOfClass:[NSUUID class]]) {
		id info2 = ((id (*)(id, SEL, id, id, long))objc_msgSend)([ci alloc], init3, uuid2, @"hakios-sim-2", 2);
		if (info2 != nil) {
			if ([info2 respondsToSelector:@selector(setLabelID:)]) kvc_try(info2, @"labelID", @"hakios-sim-2");
			if ([info2 respondsToSelector:@selector(setLabel:)]) kvc_try(info2, @"label", @"Secondary");
			[infos addObject:info2];
		}
	}
	the_active = [[cx alloc] init];
	set_typed(the_active, "_subscriptions", @"subscriptions", infos);
	set_typed(the_active, "_existingUserSubscriptions", @"existingUserSubscriptions", infos);
	set_typed(the_active, "_voicePreferred", @"voicePreferred", uuid);
	id pref_data_uuid = (kernel_data_sim() == 2 && [uuid2 isKindOfClass:[NSUUID class]]) ? uuid2 : uuid;
	set_typed(the_active, "_dataPreferred", @"dataPreferred", pref_data_uuid);
	say("active contexts (%lu): %.300s", (unsigned long)infos.count, [[the_active description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String);
}

static BOOL built_with_sim2;

static void
make_subscription(void)
{
	Class ctx_cls = objc_getClass("CTXPCServiceSubscriptionContext");
	Class info_cls = objc_getClass("CTXPCServiceSubscriptionInfo");
	BOOL has2 = sim2_present();

	if (ctx_cls == Nil || info_cls == Nil) return;
	if (the_info != nil && (built_with_sim2 || !has2)) return;
	if (the_info != nil && has2 && !built_with_sim2) {
		[the_info release];
		the_info = nil;
		[the_active release];
		the_active = nil;
	}
	built_with_sim2 = has2;
	if (the_context == nil) {
		list_once("CTXPCServiceSubscriptionContext");
		list_once("CTXPCServiceSubscriptionInfo");
		if (![ctx_cls respondsToSelector:@selector(contextWithSlot:)]) {
			say("no +contextWithSlot:");
			return;
		}
		the_context = [((id (*)(id, SEL, long))objc_msgSend)(ctx_cls, @selector(contextWithSlot:), 1) retain];
		/* 1.3: a SIM that is there and good (1.2's said isSimPresent=NO: the pane then showed "no SIM", 0 rows) */
		if ([the_context respondsToSelector:@selector(setIsSimPresent:)]) {
			((void (*)(id, SEL, BOOL))objc_msgSend)(the_context, @selector(setIsSimPresent:), YES);
		}
		if ([the_context respondsToSelector:@selector(setIsSimGood:)]) {
			((void (*)(id, SEL, BOOL))objc_msgSend)(the_context, @selector(setIsSimGood:), YES);
		}
		if ([the_context respondsToSelector:@selector(setLabelID:)]) kvc_try(the_context, @"labelID", @"hakios-sim-1");
		if ([the_context respondsToSelector:@selector(setUserDataPreferred:)]) kvc_try(the_context, @"userDataPreferred", @(kernel_data_sim() == 1));
		if ([the_context respondsToSelector:@selector(setUserDefaultVoice:)]) kvc_try(the_context, @"userDefaultVoice", @(kernel_voice_sim() == 1));
		if ([the_context respondsToSelector:@selector(setLabel:)]) kvc_try(the_context, @"label", @"Primary");
		NSString *num1 = kernel_string_for("kern.hakios.cellular_sim1_number", nil);
		if (num1.length > 0 && [the_context respondsToSelector:@selector(setPhoneNumber:)]) kvc_try(the_context, @"phoneNumber", num1);
	}
	NSMutableArray *ctxs = [NSMutableArray arrayWithObject:the_context];
	if (has2 && second_context() != nil) {
		[ctxs addObject:second_context()];
	}
	the_info = [[info_cls alloc] init];
	kvc_try(the_info, @"subscriptions", ctxs);
	kvc_try(the_info, @"subscriptionsInUse", ctxs);
	kvc_try(the_info, @"subscriptionsValid", ctxs);
	say("subscription (%lu, sim2=%d): %.300s", (unsigned long)ctxs.count, has2 ? 1 : 0, [[the_info description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String);
	make_active_contexts();
}

/*
 * (2026-12-15) Settings > General > About's "Carrier Lock" row: -[CoreTelephonyClient getActivationPolicyState:] answered
 * with a CTActivationPolicyState whose carrierLock is CTActivationPolicyCarrierUnlocked ("No SIM restrictions" on an
 * iPhone). The enum's number is not known here: each of 0..3 tried, kept the one the object's own description calls
 * ...CarrierUnlocked. nil (not answered) when none does.
 */
static id
make_policy_state(void)
{
	static id state;
	static BOOL tried;
	Class cls = objc_getClass("CTActivationPolicyState");

	if (tried || cls == Nil) {
		return state;
	}
	tried = YES;
	for (long v = 0; v < 4 && state == nil; v++) {
		id o = [[cls alloc] init];

		@try {
			[o setValue:@(v) forKey:@"carrierLock"];
		} @catch (NSException *e) {
			say("About: CTActivationPolicyState.carrierLock: %s", e.name.UTF8String);
			[o release];
			break;
		}
		NSString *d = [[o description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "];
		if ([d rangeOfString:@"CarrierUnlocked"].location != NSNotFound) {
			say("About: Carrier Lock answered with carrierLock %ld: %.200s", v, d.UTF8String);
			state = o;
		} else {
			[o release];
		}
	}
	if (state == nil) {
		say("About: no carrierLock value reads as unlocked: Carrier Lock not answered");
	}
	return state;
}

static NSString *about_carrier_name(void);       /* (at the end: the carrier bundle's name, or the modem's network) */

/* (2026-12-15) a kern.hakios string (the IMEI, ICCID and EID: readable by Settings only), nil when empty or refused */
static NSString *
kernel_string(const char *name)
{
	char buf[256] = "";
	size_t n = sizeof(buf) - 1;

	if (sysctlbyname(name, buf, &n, NULL, 0) != 0 || buf[0] == 0) {
		return nil;
	}
	buf[sizeof(buf) - 1] = 0;
	return [NSString stringWithUTF8String:buf];
}

/*
 * (2026-12-15) the instance variables of obj set by what their names say: IMEI, ICCID, the EID (Apple's CSN), the carrier's
 * name, the modem firmware, the slot (1). Strings only into string variables, numbers into number ones. How many were set.
 */
static unsigned
fill_by_names(id obj, NSString *imei, NSString *iccid, NSString *eid, NSString *fw)
{
	unsigned count = 0, set = 0;
	Ivar *ivars = class_copyIvarList(object_getClass(obj), &count);

	for (unsigned i = 0; i < count; i++) {
		const char *raw = ivar_getName(ivars[i]), *type = ivar_getTypeEncoding(ivars[i]) ?: "";
		NSString *key = [@(raw) hasPrefix:@"_"] ? [@(raw) substringFromIndex:1] : @(raw);
		NSString *low = key.lowercaseString;
		id value = nil;

		if (strncmp(type, "@\"NSString\"", 11) == 0) {
			if ([low isEqualToString:@"imei"]) value = imei;
			else if ([low isEqualToString:@"iccid"] || [low isEqualToString:@"effectiveiccid"]) value = iccid;
			else if ([low isEqualToString:@"csn"] || [low isEqualToString:@"displaycsn"] || [low isEqualToString:@"eid"]) value = eid;
			else if ([low containsString:@"carriername"]) value = about_carrier_name();
			else if ([low containsString:@"firmware"]) value = fw;
		} else if (strchr("qQiIlL", type[0]) != NULL && type[1] == 0 && [low hasPrefix:@"slot"]) {
			value = @1;
		}
		if (value != nil) {
			@try {
				[obj setValue:value forKey:key];
				set++;
			} @catch (NSException *e) {
				say("About: %s.%s: %s", object_getClassName(obj), raw, e.name.UTF8String);
			}
		}
	}
	free(ivars);
	return set;
}

/*
 * (2026-12-15) About's "Available SIMs" (IMEI) and EID: -[CoreTelephonyClient sendRequest:completionHandler:] with a
 * CTXPCMobileEquipmentInfoRequest, answered with the request's response class holding a CTMobileEquipmentInfoList of one
 * CTMobileEquipmentInfo (slot 1). The classes are looked up by name; answered only when all of it could be made (nil: not).
 */
static id
make_equipment_response(void)
{
	static BOOL listed;
	Class infoC = objc_getClass("CTMobileEquipmentInfo"), listC = objc_getClass("CTMobileEquipmentInfoList");
	Class respC = Nil;
	NSString *imei = kernel_string("kern.hakios.cellular_imei"), *iccid = kernel_string("kern.hakios.cellular_iccid");
	NSString *eid = kernel_string("kern.hakios.cellular_eid"), *fw = kernel_string("kern.hakios.cellular_fw");

	if (!listed) {
		listed = YES;
		say("About: kernel values: IMEI %s, ICCID %s, EID %s, firmware %s", imei ? "known" : "NONE", iccid ? "known" : "NONE",
		    eid ? "known" : "NONE", fw ? "known" : "NONE");
	}
	respC = objc_getClass("CTXPCMobileEquipmentInfoResponse");
	if (infoC == Nil || listC == Nil || imei == nil) {
		return nil;
	}
	id info = [[[infoC alloc] init] autorelease];
	unsigned set = fill_by_names(info, imei, iccid, eid, fw);
	id list = [[[listC alloc] init] autorelease];
	NSMutableArray *lines = [NSMutableArray arrayWithObject:info];
	NSString *imei2 = kernel_string("kern.hakios.cellular_imei2");
	NSString *iccid2 = kernel_string("kern.hakios.cellular_iccid2");

	/* the second line: slot 2, its own IMEI, and ICCID2 when SIM 2 is present */
	if (imei2 != nil || sim2_present()) {
		id info2 = [[[infoC alloc] init] autorelease];

		fill_by_names(info2, imei2 ?: imei, iccid2, nil, nil);
		@try {
			[info2 setValue:@2 forKey:@"slotId"];
			[lines addObject:info2];
		} @catch (NSException *e) {
			say("About: line 2 slotId: %s", e.name.UTF8String);
		}
	}
	@try {
		[list setValue:lines forKey:@"meInfoList"];
	} @catch (NSException *e) {
		say("About: CTMobileEquipmentInfoList.meInfoList: %s", e.name.UTF8String);
		return nil;
	}
	if (respC == Nil) {
		static int told;
		if (told++ == 0) say("About: no CTXPCMobileEquipmentInfoResponse: not answered (%u values set in the info)", set);
		return nil;
	}
	SEL init_list = sel_registerName("initWithEquipmentInfoList:");
	id resp = nil;
	BOOL placed = NO;

	if ([respC instancesRespondToSelector:init_list]) {
		@try {
			resp = [((id (*)(id, SEL, id))objc_msgSend)([respC alloc], init_list, list) autorelease];
			placed = resp != nil && [resp respondsToSelector:sel_registerName("infoList")] &&
			    ((id (*)(id, SEL))objc_msgSend)(resp, sel_registerName("infoList")) == list;
		} @catch (NSException *e) {
			say("About: -[%s initWithEquipmentInfoList:]: %s", class_getName(respC), e.name.UTF8String);
		}
	}
	static int said;
	if (said++ == 0) say("About: equipment info %s (%u values in line 1, %lu line(s))", placed ? "ANSWERED here" : "NOT answered", set,
	    (unsigned long)lines.count);
	return placed ? resp : nil;
}

static id
make_sim_status_response(id request)
{
	list_once("CTXPCSimStatusRequest");
	Class respC = Nil;
	SEL rcSel = sel_registerName("responseClass");
	if (request != nil) {
		if ([request respondsToSelector:rcSel]) {
			respC = ((Class (*)(id, SEL))objc_msgSend)(request, rcSel);
		} else if ([[request class] respondsToSelector:rcSel]) {
			respC = ((Class (*)(id, SEL))objc_msgSend)([request class], rcSel);
		}
	}
	if (respC == Nil) respC = objc_getClass("CTXPCSimStatusResponse");
	if (respC == Nil) respC = objc_getClass("CTXPCGetSimStatusResponse");
	if (respC == Nil) respC = objc_getClass("CTXPCStringResponse");
	if (respC == Nil) {
		static int told_nil;
		if (told_nil++ == 0) say("CommCenter CTXPCSimStatusRequest: no response class found");
		return nil;
	}
	list_once(class_getName(respC));
	id ctx = nil;
	@try { ctx = [request valueForKey:@"context"]; } @catch (NSException *e) {}
	BOOL is_slot2 = is_slot2_ctx(ctx);
	const char *sym = (!is_slot2 || sim2_present()) ? "kCTSIMSupportSIMStatusReady" : "kCTSIMSupportSIMStatusNotInserted";
	NSString **st = (NSString **)dlsym(RTLD_DEFAULT, sym);
	NSString *val = (st != NULL && *st != nil) ? *st : @(sym);
	id resp = nil;
	static const char *const inits[] = { "initWithSimStatus:", "initWithStatus:", "initWithString:" };
	for (size_t i = 0; resp == nil && i < sizeof(inits) / sizeof(inits[0]); i++) {
		SEL s = sel_registerName(inits[i]);
		if ([respC instancesRespondToSelector:s]) {
			@try {
				resp = [((id (*)(id, SEL, id))objc_msgSend)([respC alloc], s, val) autorelease];
			} @catch (NSException *e) {}
		}
	}
	if (resp == nil) {
		resp = [[[respC alloc] init] autorelease];
		@try { [resp setValue:val forKey:@"simStatus"]; } @catch (NSException *e) {
			@try { [resp setValue:val forKey:@"status"]; } @catch (NSException *e2) {
				@try { [resp setValue:val forKey:@"string"]; } @catch (NSException *e3) {}
			}
		}
	}
	static int told_sim;
	if (told_sim++ < 6) {
		say("CommCenter CTXPCSimStatusRequest (%s) slot=%d -> %s (resp=%.160s)", class_getName(respC), is_slot2 ? 2 : 1,
		    val.UTF8String, resp ? [[resp description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String : "nil");
	}
	return resp;
}

@interface HakiosFakeCommCenter : NSProxy {
@public
	id real;
	BOOL sync;           /* from a synchronous proxy getter: the caller waits for the completion inline */
}
@end

@implementation HakiosFakeCommCenter

- (NSMethodSignature *)methodSignatureForSelector:(SEL)sel
{
	return [real methodSignatureForSelector:sel];
}

/* the last argument is a completion block taking (value, NSError *): call it with (value, nil) */
static BOOL
answer_with(NSInvocation *inv, id value, BOOL sync)
{
	NSMethodSignature *sig = inv.methodSignature;
	NSUInteger last = sig.numberOfArguments - 1;

	if (value == nil || last < 2 || strncmp([sig getArgumentTypeAtIndex:last], "@?", 2) != 0) {
		return NO;
	}
	void (^done)(id, id) = nil;
	[inv getArgument:&done atIndex:(NSInteger)last];
	if (done == nil) {
		return YES;
	}
	if (sync) {
		done(value, nil);
	} else {
		void (^later)(id, id) = [done copy];
		id kept = [value retain];
		dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
			later(kept, nil);
			[later release];
			[kept release];
		});
	}
	return YES;
}

static BOOL
answer_void_err(NSInvocation *inv, BOOL sync)
{
	NSMethodSignature *sig = inv.methodSignature;
	NSUInteger last = sig.numberOfArguments - 1;
	if (last < 2 || strncmp([sig getArgumentTypeAtIndex:last], "@?", 2) != 0) {
		return NO;
	}
	void (^done)(id) = nil;
	[inv getArgument:&done atIndex:(NSInteger)last];
	if (done == nil) return YES;
	if (sync) {
		done(nil);
	} else {
		void (^later)(id) = [done copy];
		dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
			later(nil);
			[later release];
		});
	}
	return YES;
}

- (void)forwardInvocation:(NSInvocation *)inv
{
	const char *name = sel_getName(inv.selector);
	BOOL answered = NO;

	make_subscription();
	if (strcmp(name, "getSubscriptionInfo:") == 0) {
		answered = answer_with(inv, the_info, sync);
	} else if (strcmp(name, "getCurrentDataSubscriptionContext:") == 0 ||
	    strcmp(name, "getPreferredDataSubscriptionContext:") == 0) {
		answered = answer_with(inv, active_data_context(), sync);
	} else if (strcmp(name, "setActiveUserDataSelection:completion:") == 0 ||
	    strcmp(name, "setUserDataPreferred:completion:") == 0) {
		__unsafe_unretained id req_ctx = nil;
		if (inv.methodSignature.numberOfArguments > 2) {
			[inv getArgument:&req_ctx atIndex:2];
		}
		kernel_data_sim_set(is_slot2_ctx(req_ctx) ? 2 : 1, "CommCenter data SIM switch");
		answered = answer_void_err(inv, sync);
	} else if (strcmp(name, "getActiveContexts:") == 0) {
		answered = the_active != nil && answer_with(inv, the_active, sync);
	} else if (strcmp(name, "getSIMStatus:completion:") == 0) {
		/* CoreTelephony's kCTSIMSupportSIMStatusReady is this very string */
		__unsafe_unretained id req_ctx = nil;
		if (inv.methodSignature.numberOfArguments > 2) {
			[inv getArgument:&req_ctx atIndex:2];
		}
		if (is_slot2_ctx(req_ctx) && !sim2_present()) {
			answered = answer_with(inv, @"kCTSIMSupportSIMStatusNotInserted", sync);
		} else {
			answered = answer_with(inv, @"kCTSIMSupportSIMStatusReady", sync);
		}
	} else if (strcmp(name, "getActivationPolicyState:") == 0) {
		answered = answer_with(inv, make_policy_state(), sync);
	} else if (strcmp(name, "sendRequest:completionHandler:") == 0 && inv.methodSignature.numberOfArguments > 2) {
		/* (2026-12-15) About's EID: which request About sends (its class and contents), the first 12 */
		static int told;
		__unsafe_unretained id request = nil;

		[inv getArgument:&request atIndex:2];
		if (request != nil && strcmp(object_getClassName(request), "CTXPCMobileEquipmentInfoRequest") == 0) {
			answered = answer_with(inv, make_equipment_response(), sync);
		} else if (request != nil && strcmp(object_getClassName(request), "CTXPCSimStatusRequest") == 0) {
			answered = answer_with(inv, make_sim_status_response(request), sync);
		}
		if (told < 12 && !answered) {
			told++;
			say("CommCenter request %d: %s %.300s", told, request != nil ? object_getClassName(request) : "nil",
			    [[request description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String ?: "");
		}
	}
	@synchronized (ct_seen) {
		NSString *key = @(name);
		if (![ct_seen containsObject:key]) {
			[ct_seen addObject:key];
			say("CommCenter asked %s (%s)%s", name, inv.methodSignature ? "signature" : "?", answered ? ": ANSWERED here" : "");
		}
	}
	if (!answered) {
		[inv invokeWithTarget:real];
	}
}

- (BOOL)respondsToSelector:(SEL)sel
{
	return [real respondsToSelector:sel];
}

- (void)dealloc
{
	[real release];
	[super dealloc];
}

@end

static id
wrap_proxy(id proxy, BOOL sync)
{
	if (proxy == nil) return nil;
	HakiosFakeCommCenter *f = [HakiosFakeCommCenter alloc];
	f->real = [proxy retain];
	f->sync = sync;
	return [f autorelease];
}

/*
 * (12-01) the error handlers of CommCenter's proxies, logged: a request not answered above goes to CommCenter, which does
 * not run here, and ends in the caller's error handler -- the suspect for the rows going grey in a Settings open a while.
 * The first 5 errors, then each one whose domain/code differs from the one before, then every 100th.
 */
static void
ct_error_seen(NSError *e)
{
	static int count;
	static NSInteger last_code;
	static NSUInteger last_domain;
	int n;
	BOOL changed;

	@synchronized ([NSObject class]) {
		n = ++count;
		changed = e.code != last_code || e.domain.hash != last_domain;
		last_code = e.code;
		last_domain = e.domain.hash;
	}
	if (strcmp(getprogname(), "SpringBoard") != 0 && (n <= 5 || changed || n % 100 == 0)) {
		say("CommCenter error #%d: %s %ld %.160s", n, e.domain.UTF8String ?: "?", (long)e.code,
		    [e.localizedDescription stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String ?: "");
	}
}

static id
wrap_handler(id handler)
{
	if (handler == nil) return nil;
	void (^theirs)(NSError *) = [handler copy];
	void (^mine)(NSError *) = [^(NSError *e) { ct_error_seen(e); theirs(e); } copy];
	[theirs release];       /* (the block copied above keeps it) */
	return [mine autorelease];
}

static id (*orig_proxy1)(id, SEL, id);
static id my_proxy1(id self, SEL _cmd, id handler) { return wrap_proxy(orig_proxy1(self, _cmd, wrap_handler(handler)), NO); }
static id (*orig_proxy2)(id, SEL, id);
static id my_proxy2(id self, SEL _cmd, id handler) { return wrap_proxy(orig_proxy2(self, _cmd, wrap_handler(handler)), YES); }
static id (*orig_proxy3)(id, SEL, id);
static id my_proxy3(id self, SEL _cmd, id handler) { return wrap_proxy(orig_proxy3(self, _cmd, wrap_handler(handler)), YES); }
static id (*orig_proxy4)(id, SEL, id, id);
static id my_proxy4(id self, SEL _cmd, id queue, id handler) { return wrap_proxy(orig_proxy4(self, _cmd, queue, wrap_handler(handler)), NO); }

static BOOL done_ct;

static void
hook_ct(Class cls)
{
	hook_one(cls, "proxyWithErrorHandler:", "@24@0:8@?16", (IMP)my_proxy1, (IMP *)&orig_proxy1);
	hook_one(cls, "synchronousProxyWithErrorHandler:", "@24@0:8@?16", (IMP)my_proxy2, (IMP *)&orig_proxy2);
	hook_one(cls, "proxyWithErrorHandler_sync:", "@24@0:8@?16", (IMP)my_proxy3, (IMP *)&orig_proxy3);
	hook_one(cls, "proxyWithQueue:errorHandler:", "@32@0:8@16@?24", (IMP)my_proxy4, (IMP *)&orig_proxy4);
}

static BOOL done_tether, done_usage, done_cache, done_list, done_spec, done_detail, done_pref;

/*
 * (12-01, iOS 27) the rows' state. 27 has no PSUIPrefsListController (the 16.5 hooks above never attach), and the Cellular /
 * Personal Hotspot rows went grey at random in a Settings open a while -- right at launch, grey after the main list was
 * rebuilt (seen when a follow-up arrived). Preferences.framework's helpers for those rows ask MobileGestalt, which says this
 * phone has neither: +[PSCellularDataSettingsDetail deviceSupportsCellularData], +[PSHotspotModeSettingsDetail
 * deviceSupportsPersonalHotspot] -> YES here; +[PSCellularDataSettingsDetail isEnabled] -> the kernel's data session (as the
 * Cellular Data switch). Each answer logged when it changes.
 */
static BOOL
my_supports(id self, SEL _cmd)
{
	static int told;
	if (told++ < 4) say("+[%s %s] -> YES (ours)", class_getName(self), sel_getName(_cmd));
	return YES;
}

/*
 * (12-01, all53) the helpers above were never even called while the rows went grey. So the greying itself is caught: a row
 * is disabled by its specifier's "enabled" property (-[PSSpecifier setProperty:forKey:]) or its cell's -setCellEnabled:.
 * For the rows CELLULAR and PERSONAL_HOTSPOT only (both work on this phone: mobile data and the kernel's hotspot), a NO is
 * turned into YES, and each such attempt is logged with the caller's stack (image + offset, for work/syms27.txt).
 */
static BOOL
ours_row(id specifier)
{
	id ident = [specifier respondsToSelector:@selector(identifier)] ? [specifier performSelector:@selector(identifier)] : nil;
	return [ident isKindOfClass:[NSString class]] &&
	    ([ident isEqualToString:@"CELLULAR"] || [ident isEqualToString:@"PERSONAL_HOTSPOT"]);
}

static void
say_stack(const char *what, id specifier)
{
	static int told;
	if (told++ >= 12) return;
	id ident = [specifier performSelector:@selector(identifier)];
	say("%s for %s: turned into YES; called from:", what, [ident UTF8String]);
	NSArray *frames = [NSThread callStackSymbols];
	for (NSUInteger i = 2; i < frames.count && i < 16; i++) {
		say("   %s", [[frames objectAtIndex:i] UTF8String]);
	}
}

static void (*orig_set_property)(id, SEL, id, id);

static void
my_set_property(id self, SEL _cmd, id value, id key)
{
	if ([key isKindOfClass:[NSString class]] && [(NSString *)key length] == 7 && [key isEqualToString:@"enabled"] &&
	    [value respondsToSelector:@selector(boolValue)] && ![value boolValue] && ours_row(self)) {
		say_stack("specifier enabled=NO", self);
		value = [NSNumber numberWithBool:YES];
	}
	orig_set_property(self, _cmd, value, key);
}

static void (*orig_cell_enabled)(id, SEL, BOOL);
static void
my_cell_enabled(id self, SEL _cmd, BOOL enabled)
{
	if (!enabled) {
		id spec = [self respondsToSelector:@selector(specifier)] ? [self performSelector:@selector(specifier)] : nil;
		if (spec != nil && ours_row(spec)) {
			say_stack("cell setCellEnabled:NO", spec);
			enabled = YES;
		}
	}
	orig_cell_enabled(self, _cmd, enabled);
}

/*
 * (12-01, all55) a watcher of the rows themselves: they still went dim (not tappable) with Settings open the whole time,
 * and none of the hooks above saw it. Every 3 s, on the main thread, the cells on screen whose text says Cellular or
 * Personal Hotspot are described -- the cell's class, userInteractionEnabled, alpha, its labels' enabled, and its
 * specifier's class, identifier and properties -- and the description is logged whenever it changes.
 */
/* (all57) the first label under V whose text is Cellular or Personal Hotspot: 27's list cells keep their text in a content
 * configuration's own label views, not in textLabel (all56's watcher found no row at all) */
static UILabel *
row_label(UIView *v, int depth)
{
	if (depth > 12) return nil;
	if ([v isKindOfClass:[UILabel class]]) {
		NSString *t = ((UILabel *)v).text;
		if ([t isEqualToString:@"Cellular"] || [t isEqualToString:@"Personal Hotspot"]) return (UILabel *)v;
	}
	for (UIView *s in v.subviews) {
		UILabel *l = row_label(s, depth + 1);
		if (l != nil) return l;
	}
	return nil;
}

static void
find_rows(UIView *v, NSMutableArray *out, int depth)
{
	if (depth > 40) return;
	if (([v isKindOfClass:[UITableViewCell class]] || [v isKindOfClass:[UICollectionViewCell class]]) && row_label(v, 0) != nil) {
		[out addObject:v];
		return;
	}
	for (UIView *s in v.subviews) find_rows(s, out, depth + 1);
}

static NSString *
short_props(id spec)
{
	if (![spec respondsToSelector:@selector(properties)]) return @"-";
	NSDictionary *p = [spec performSelector:@selector(properties)];
	if (![p isKindOfClass:[NSDictionary class]]) return @"-";
	NSMutableArray *parts = [NSMutableArray array];
	for (id k in [[p allKeys] sortedArrayUsingSelector:@selector(compare:)]) {
		id v = [p objectForKey:k];
		NSString *d = [v isKindOfClass:[NSString class]] || [v isKindOfClass:[NSNumber class]] ? [v description] :
		    NSStringFromClass([v class]);
		[parts addObject:[NSString stringWithFormat:@"%@=%@", k, d.length > 40 ? [d substringToIndex:40] : d]];
	}
	return [parts componentsJoinedByString:@" "];
}

static void
watch_rows(void)
{
	static NSMutableDictionary *last;
	if (last == nil) last = [[NSMutableDictionary alloc] init];
	NSMutableArray *rows = [NSMutableArray array];
	/* (12-09) a scene app's windows are its scenes' ([UIApplication windows] is empty in Settings 27: nothing was ever seen) */
	NSMutableArray *windows = [NSMutableArray array];
	for (UIScene *scene in [UIApplication sharedApplication].connectedScenes) {
		if ([scene isKindOfClass:[UIWindowScene class]]) [windows addObjectsFromArray:((UIWindowScene *)scene).windows];
	}
	if (windows.count == 0) [windows addObjectsFromArray:[UIApplication sharedApplication].windows];
	for (UIWindow *w in windows) find_rows(w, rows, 0);
	static int saidRows;
	static NSUInteger lastOurs = (NSUInteger)-1;
	NSUInteger oursNow = 0;
	for (UIView *cell in rows) {
		id sp = [cell respondsToSelector:@selector(specifier)] ? [cell performSelector:@selector(specifier)] : nil;
		NSString *t = row_label(cell, 0).text;
		if ((sp != nil && ours_row(sp)) || [t isEqualToString:@"Cellular"] || [t isEqualToString:@"Personal Hotspot"] ||
		    [t isEqualToString:@"Mobile Data"]) oursNow++;
	}
	if (saidRows < 3 || oursNow != lastOurs) {
		saidRows++;
		lastOurs = oursNow;
		say("row watch: %lu windows, %lu rows, %lu ours", (unsigned long)windows.count, (unsigned long)rows.count,
		    (unsigned long)oursNow);
	}
	for (UIView *cell in rows) {
		UILabel *label = row_label(cell, 0);
		NSString *text = label.text;
		id spec = [cell respondsToSelector:@selector(specifier)] ? [cell performSelector:@selector(specifier)] : nil;
		/* (12-09) only our two rows: as written the keeper would have re-enabled any disabled row of Settings */
		if (!((spec != nil && ours_row(spec)) || [text isEqualToString:@"Cellular"] || [text isEqualToString:@"Personal Hotspot"] ||
		    [text isEqualToString:@"Mobile Data"])) continue;
		id disabled = @"-";
		if ([cell respondsToSelector:@selector(configurationState)]) {
			@try { disabled = [cell valueForKeyPath:@"configurationState.disabled"]; } @catch (NSException *e) { disabled = @"?"; }
		}
		NSString *d = [NSString stringWithFormat:@"%@ uie=%d alpha=%.2f content.alpha=%.2f label.enabled=%d label.alpha=%.2f "
		    "label.color=%@ notEnabledTrait=%d cell.notEnabledTrait=%d state.disabled=%@ cellEnabled=%@ spec=%@(%@) %@",
		    NSStringFromClass([cell class]), cell.userInteractionEnabled, cell.alpha,
		    [cell isKindOfClass:[UITableViewCell class]] || [cell isKindOfClass:[UICollectionViewCell class]] ?
		        [(id)cell contentView].alpha : -1.0,
		    label.enabled, label.alpha, [label.textColor description],
		    (label.accessibilityTraits & UIAccessibilityTraitNotEnabled) != 0, (cell.accessibilityTraits & UIAccessibilityTraitNotEnabled) != 0,
		    disabled, [cell respondsToSelector:@selector(cellEnabled)] ? [cell valueForKey:@"cellEnabled"] : @"-",
		    spec ? NSStringFromClass([spec class]) : @"nil",
		    [spec respondsToSelector:@selector(identifier)] ? [spec performSelector:@selector(identifier)] : @"-",
		    short_props(spec)];
		NSString *key = text ?: @"?";
		if (![[last objectForKey:key] isEqualToString:d]) {
			[last setObject:d forKey:key];
			say("row \"%s\": %.900s", key.UTF8String, d.UTF8String);
		}
		/*
		 * (12-01, owner: these two rows are OURS -- added for this phone, both work -- keep them usable.) Whatever made the
		 * row dim, it is undone here, each part that was off named once: the cell, its content, its label, its specifier.
		 */
		NSMutableArray *fixed = [NSMutableArray array];
		if (!cell.userInteractionEnabled) { cell.userInteractionEnabled = YES; [fixed addObject:@"interaction"]; }
		if (cell.alpha < 0.99) { cell.alpha = 1; [fixed addObject:@"alpha"]; }
		if ([cell isKindOfClass:[UITableViewCell class]] || [cell isKindOfClass:[UICollectionViewCell class]]) {
			UIView *content = [(id)cell contentView];
			if (content.alpha < 0.99) { content.alpha = 1; [fixed addObject:@"content alpha"]; }
		}
		if (!label.enabled) { label.enabled = YES; [fixed addObject:@"label"]; }
		if (label.alpha < 0.99) { label.alpha = 1; [fixed addObject:@"label alpha"]; }
		if ([cell respondsToSelector:@selector(cellEnabled)] && ![[cell valueForKey:@"cellEnabled"] boolValue] &&
		    [cell respondsToSelector:@selector(setCellEnabled:)]) {
			((void (*)(id, SEL, BOOL))objc_msgSend)(cell, @selector(setCellEnabled:), YES);
			[fixed addObject:@"cellEnabled"];
		}
		if (spec != nil && ours_row(spec) && [spec respondsToSelector:@selector(propertyForKey:)]) {
			id en = [spec performSelector:@selector(propertyForKey:) withObject:@"enabled"];
			if (en != nil && [en respondsToSelector:@selector(boolValue)] && ![en boolValue]) {
				((void (*)(id, SEL, id, id))objc_msgSend)(spec, @selector(setProperty:forKey:), @YES, @"enabled");
				[fixed addObject:@"specifier"];
			}
		}
		if (fixed.count > 0) {
			static int told;
			if ([cell respondsToSelector:@selector(setNeedsUpdateConfiguration)]) {
				[(id)cell setNeedsUpdateConfiguration];
			}
			if (told++ < 20) say("row \"%s\" was dim (%s): made usable again", key.UTF8String,
			    [[fixed componentsJoinedByString:@", "] UTF8String]);
		}
	}
}

static void
start_row_watch(void)
{
	static dispatch_source_t t;
	if (t != NULL) return;
	t = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
	dispatch_source_set_timer(t, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC), 1 * NSEC_PER_SEC, NSEC_PER_SEC / 4);
	dispatch_source_set_event_handler(t, ^{
		@autoreleasepool {
			@try {
				watch_rows();
			} @catch (NSException *e) {
				say("row watch: %s", e.reason.UTF8String ?: "?");
			}
		}
	});
	dispatch_resume(t);
}

static BOOL
my_detail_enabled(id self, SEL _cmd)
{
	static int last = -1;
	BOOL up = data_switch_on();
	if (last != up) say("+[PSCellularDataSettingsDetail isEnabled] -> %s (the kernel's data session)", up ? "YES" : "NO");
	last = up;
	return up;
}

/* (2026-12-15) +[PSCellularDataSettingsDetail setEnabled:]: mobile data on / off (kern.hakios.cellular_mode) */
static void
my_detail_set(id self, SEL _cmd, BOOL on)
{
	data_switch_set(on, "+[PSCellularDataSettingsDetail setEnabled:]");
}

/*
 * (2.2) Single-SIM: BOOL switch @(data_switch_on()).
 * Dual-SIM (sim2_present()): PSUICellularDataSpecifier is a list picker whose values are
 *   @0 = planItems[0] (SIM 1), @1 = planItems[1] (SIM 2), and Off (e.g. @(-1) or @2).
 */
static id
dual_sim_off_value(id self, id specifier)
{
	id target = (specifier != nil && [specifier respondsToSelector:@selector(values)]) ? specifier : self;
	if (target != nil && [target respondsToSelector:@selector(values)]) {
		NSArray *vals = [target performSelector:@selector(values)];
		if ([vals isKindOfClass:[NSArray class]]) {
			for (id v in vals) {
				if ([v isKindOfClass:[NSNumber class]]) {
					long iv = [v integerValue];
					if (iv != 0 && iv != 1) return v;
				} else if (v != nil) {
					return v;
				}
			}
		}
	}
	return @(-1);
}

static id
my_spec_enabled(id self, SEL _cmd, id specifier)
{
	if (sim2_present()) {
		static int logged_vals;
		if (logged_vals++ < 3) {
			id target = (specifier != nil && [specifier respondsToSelector:@selector(values)]) ? specifier : self;
			id vals = (target != nil && [target respondsToSelector:@selector(values)]) ? [target performSelector:@selector(values)] : nil;
			say("Settings: dual-SIM _isCellularDataEnabled: values=%.160s data_on=%d data_sim=%d",
			    vals ? [[vals description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String : "nil",
			    data_switch_on() ? 1 : 0, kernel_data_sim());
		}
		if (!data_switch_on()) {
			return dual_sim_off_value(self, specifier);
		}
		return @(kernel_data_sim() == 2 ? 1 : 0);
	}
	return @(data_switch_on());
}

/*
 * (2026-12-15, owner's test of the airplane build) Settings' Cellular Data switch did nothing: on iOS 27 its flip no longer
 * reaches -_setCellularDataEnabled:specifier: (hooked, never called). Every switch of a Settings pane goes through
 * -[PSListController setPreferenceValue:specifier:] (the flip) and -readPreferenceValue: (what it shows), with the
 * specifier's setter/getter selectors: the ones named ...CellularDataEnabled... (not the per-app ones) are answered here as
 * Control Center's button is -- the flip turns mobile data off or on (kern.hakios.cellular_mode), and the switch shows the
 * kernel's state, so it follows a change made in Control Center when the pane is shown again.
 */
static SEL
spec_selector(id specifier, const char *name)
{
	Ivar iv;
	SEL sel = NULL;

	char under[32];

	if (specifier == nil) {
		return NULL;
	}
	snprintf(under, sizeof(under), "_%s", name);
	if ((iv = class_getInstanceVariable(object_getClass(specifier), name)) == NULL &&
	    (iv = class_getInstanceVariable(object_getClass(specifier), under)) == NULL) {
		return NULL;
	}
	memcpy(&sel, (char *)(void *)specifier + ivar_getOffset(iv), sizeof(sel));
	return sel;
}

static BOOL
is_data_switch(SEL sel)
{
	const char *name = sel != NULL ? sel_getName(sel) : NULL;

	return name != NULL && strstr(name, "CellularDataEnabled") != NULL && strstr(name, "App") == NULL &&
	    strstr(name, "Bundle") == NULL;
}

static id hakios_plan1, hakios_plan2;
static void refresh_plan_items(void);

static BOOL
is_switch_specifier(id spec)
{
	if (spec == nil) return YES;
	if ([spec respondsToSelector:sel_registerName("cellType")]) {
		long ct = ((long (*)(id, SEL))objc_msgSend)(spec, sel_registerName("cellType"));
		/* PSLinkCell=1, PSLinkListCell=2, PSListItemCell=3, PSSwitchCell=6 */
		return ct == 6;
	}
	return !sim2_present();
}

static int
extract_sim_slot_from_obj(id obj)
{
	if (obj == nil) return 0;
	if (obj == hakios_plan2 || obj == second_context()) return 2;
	if (obj == hakios_plan1 || obj == the_context) return 1;
	if ([obj respondsToSelector:@selector(slotID)]) {
		long s = ((long (*)(id, SEL))objc_msgSend)(obj, @selector(slotID));
		if (s == 1 || s == 2) return (int)s;
	}
	if ([obj respondsToSelector:@selector(uuid)]) {
		id u = [obj performSelector:@selector(uuid)];
		NSString *us = [u respondsToSelector:@selector(UUIDString)] ? [u UUIDString] : [u description];
		if ([us isKindOfClass:[NSString class]]) {
			if ([us hasSuffix:@"0002"]) return 2;
			if ([us hasSuffix:@"0001"]) return 1;
		}
	}
	if ([obj respondsToSelector:@selector(iccid)]) {
		id ic = [obj performSelector:@selector(iccid)];
		NSString *ic2 = kernel_string_for("kern.hakios.cellular_iccid2", nil);
		if ([ic isKindOfClass:[NSString class]] && ic2 != nil && [ic isEqualToString:ic2]) return 2;
		NSString *ic1 = kernel_string_for("kern.hakios.cellular_iccid", nil);
		if ([ic isKindOfClass:[NSString class]] && ic1 != nil && [ic isEqualToString:ic1]) return 1;
	}
	if ([obj respondsToSelector:sel_registerName("propertyForKey:")]) {
		id pi = ((id (*)(id, SEL, id))objc_msgSend)(obj, sel_registerName("propertyForKey:"), @"PSCellularPlanItemKey");
		if (pi != nil) {
			int r = extract_sim_slot_from_obj(pi);
			if (r != 0) return r;
		}
		id ctx = ((id (*)(id, SEL, id))objc_msgSend)(obj, sel_registerName("propertyForKey:"), @"PSSubscriptionContextKey");
		if (ctx != nil) {
			int r = extract_sim_slot_from_obj(ctx);
			if (r != 0) return r;
		}
	}
	NSString *desc = [obj description];
	if ([desc isKindOfClass:[NSString class]]) {
		if ([desc containsString:@"000000000002"] || [desc containsString:@"hakios-sim-2"] ||
		    [desc containsString:@"SlotTwo"] || [desc containsString:@"Secondary"] || [desc containsString:@"副号"]) {
			return 2;
		}
		if ([desc containsString:@"000000000001"] || [desc containsString:@"hakios-sim-1"] ||
		    [desc containsString:@"SlotOne"] || [desc containsString:@"Primary"] || [desc containsString:@"主号"]) {
			return 1;
		}
	}
	return 0;
}

static BOOL
is_voice_line_sel(SEL sel)
{
	const char *name = sel != NULL ? sel_getName(sel) : NULL;
	return name != NULL && strstr(name, "DefaultVoiceLine") != NULL;
}

static void (*orig_set_pref)(id, SEL, id, id);
static void
my_set_pref(id self, SEL _cmd, id value, id specifier)
{
	SEL setter = spec_selector(specifier, "setter");
	static unsigned told;

	if (told < 24) {
		told++;
		say("Settings: a switch/pref changed: setter %s valCls=%s val=%.120s",
		    setter != NULL ? sel_getName(setter) : "(none)",
		    value ? object_getClassName(value) : "nil",
		    value ? [[value description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String : "nil");
	}
	if (is_voice_line_sel(setter)) {
		int target_voice = 0;
		if ([value isKindOfClass:[NSNumber class]]) {
			long iv = [value integerValue];
			if (iv == 0) target_voice = 1;
			else if (iv == 1) target_voice = 2;
		} else {
			target_voice = extract_sim_slot_from_obj(value);
		}
		if (target_voice == 1 || target_voice == 2) {
			kernel_voice_sim_set(target_voice, "Settings setPreferenceValue DefaultVoiceLine");
			refresh_plan_items();
			orig_set_pref(self, _cmd, value, specifier);
			return;
		}
	}
	if (is_data_switch(setter)) {
		if (sim2_present() && !is_switch_specifier(specifier)) {
			if ([value isKindOfClass:[NSNumber class]]) {
				long iv = [value integerValue];
				if (iv == 0 || iv == 1) {
					int target_sim = (iv == 1) ? 2 : 1;
					if (!data_switch_on()) data_switch_set(YES, "Settings Dual-SIM data enabled");
					kernel_data_sim_set(target_sim, "Settings setPreferenceValue Dual-SIM index");
					refresh_plan_items();
					orig_set_pref(self, _cmd, value, specifier);
					return;
				}
				data_switch_set(NO, "Settings Dual-SIM data -> Off");
				orig_set_pref(self, _cmd, value, specifier);
				return;
			} else if (value == nil || [value isKindOfClass:[NSNull class]]) {
				data_switch_set(NO, "Settings Dual-SIM data -> Off (<null>)");
				orig_set_pref(self, _cmd, value, specifier);
				return;
			}
		}
		int target_sim = extract_sim_slot_from_obj(value);
		if (target_sim == 0) target_sim = extract_sim_slot_from_obj(specifier);
		if (target_sim == 1 || target_sim == 2) {
			if (!data_switch_on()) data_switch_set(YES, "Settings Dual-SIM data enabled");
			kernel_data_sim_set(target_sim, "Settings setPreferenceValue data SIM switch");
			refresh_plan_items();
			orig_set_pref(self, _cmd, value, specifier);
			return;
		}
		if ([value isKindOfClass:[NSNumber class]] && is_switch_specifier(specifier)) {
			BOOL on = [value boolValue];
			say("Settings' Cellular Data switch (%s): %s", sel_getName(setter), on ? "on" : "off");
			data_switch_set(on, on ? "Settings' Cellular Data switch: on" : "Settings' Cellular Data switch: off");
			return;
		}
	}
	orig_set_pref(self, _cmd, value, specifier);
}

static void hook_cellular_classes(void);

static void (*orig_perform_setter)(id, SEL, id);
static void
my_perform_setter(id self, SEL _cmd, id value)
{
	SEL setter = spec_selector(self, "setter");
	static unsigned told;

	if (told < 24) {
		told++;
		say("Settings: performSetterWithValue: %s valCls=%s val=%.120s",
		    setter != NULL ? sel_getName(setter) : "(none)",
		    value ? object_getClassName(value) : "nil",
		    value ? [[value description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String : "nil");
	}
	if (is_voice_line_sel(setter)) {
		int target_voice = 0;
		if ([value isKindOfClass:[NSNumber class]]) {
			long iv = [value integerValue];
			if (iv == 0) target_voice = 1;
			else if (iv == 1) target_voice = 2;
		} else {
			target_voice = extract_sim_slot_from_obj(value);
		}
		if (target_voice == 1 || target_voice == 2) {
			kernel_voice_sim_set(target_voice, "Settings performSetter DefaultVoiceLine");
			refresh_plan_items();
			orig_perform_setter(self, _cmd, value);
			return;
		}
	}
	if (is_data_switch(setter)) {
		if (sim2_present() && !is_switch_specifier(self)) {
			if ([value isKindOfClass:[NSNumber class]]) {
				long iv = [value integerValue];
				if (iv == 0 || iv == 1) {
					int target_sim = (iv == 1) ? 2 : 1;
					if (!data_switch_on()) data_switch_set(YES, "Settings Dual-SIM data enabled");
					kernel_data_sim_set(target_sim, "Settings performSetter Dual-SIM index");
					refresh_plan_items();
					orig_perform_setter(self, _cmd, value);
					return;
				}
				data_switch_set(NO, "Settings Dual-SIM data -> Off");
				orig_perform_setter(self, _cmd, value);
				return;
			} else if (value == nil || [value isKindOfClass:[NSNull class]]) {
				data_switch_set(NO, "Settings Dual-SIM data -> Off (<null>)");
				orig_perform_setter(self, _cmd, value);
				return;
			}
		}
		int target_sim = extract_sim_slot_from_obj(value);
		if (target_sim == 0) target_sim = extract_sim_slot_from_obj(self);
		if (target_sim == 1 || target_sim == 2) {
			if (!data_switch_on()) data_switch_set(YES, "Settings Dual-SIM data enabled");
			kernel_data_sim_set(target_sim, "Settings performSetter data SIM switch");
			refresh_plan_items();
			orig_perform_setter(self, _cmd, value);
			return;
		}
		if ([value isKindOfClass:[NSNumber class]] && is_switch_specifier(self)) {
			BOOL on = [value boolValue];
			data_switch_set(on, on ? "Settings' Cellular Data switch (performSetterWithValue:): on" :
			    "Settings' Cellular Data switch (performSetterWithValue:): off");
			return;
		}
	}
	orig_perform_setter(self, _cmd, value);
}

static id (*orig_perform_getter)(id, SEL);
static id
my_perform_getter(id self, SEL _cmd)
{
	if (is_data_switch(spec_selector(self, "getter"))) {
		hook_cellular_classes();
		if (is_switch_specifier(self)) {
			return @(data_switch_on());
		}
	}
	return orig_perform_getter(self, _cmd);
}

static BOOL
sender_on(id sender, BOOL *known)
{
	*known = YES;
	if ([sender respondsToSelector:sel_registerName("isOn")]) {
		return ((BOOL (*)(id, SEL))objc_msgSend)(sender, sel_registerName("isOn"));
	}
	if ([sender isKindOfClass:[NSNumber class]]) {
		return [sender boolValue];
	}
	*known = NO;
	return NO;
}

static void (*orig_cell_set_spec)(id, SEL, id, id);
static void
my_cell_set_spec(id self, SEL _cmd, id value, id specifier)
{
	say("Settings: -[%s %s] valCls=%s val=%.120s spec=%.80s",
	    class_getName(object_getClass(self)), sel_getName(_cmd),
	    value ? object_getClassName(value) : "nil",
	    value ? [[value description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String : "nil",
	    specifier ? [[specifier description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String : "nil");
	int target_sim = extract_sim_slot_from_obj(value);
	if (target_sim == 0) target_sim = extract_sim_slot_from_obj(specifier);
	if (target_sim == 1 || target_sim == 2) {
		if (!data_switch_on()) data_switch_set(YES, "Settings Dual-SIM data enabled");
		kernel_data_sim_set(target_sim, "Settings setCellularDataEnabled data SIM switch");
		refresh_plan_items();
		if (orig_cell_set_spec != NULL) orig_cell_set_spec(self, _cmd, value, specifier);
		return;
	}
	BOOL known, on = sender_on(value, &known);
	if (known) {
		data_switch_set(on, on ? "Settings' Cellular Data switch: on" : "Settings' Cellular Data switch: off");
		return;
	}
	if (orig_cell_set_spec != NULL) {
		orig_cell_set_spec(self, _cmd, value, specifier);
	}
}

static void
hook_cellular_classes(void)
{
	static BOOL done;
	unsigned count = 0, hooked = 0;
	Class *classes;

	if (done) {
		return;
	}
	done = YES;
	classes = objc_copyClassList(&count);
	for (unsigned i = 0; classes != NULL && i < count; i++) {
		const char *name = class_getName(classes[i]);
		unsigned n = 0;
		Method *methods;

		if (name == NULL || strstr(name, "Cellular") == NULL || (methods = class_copyMethodList(classes[i], &n)) == NULL) {
			continue;
		}
		for (unsigned j = 0; j < n; j++) {
			const char *sel = sel_getName(method_getName(methods[j]));

			if (strcmp(sel, "setCellularDataEnabled:specifier:") == 0) {
				IMP prev = method_setImplementation(methods[j], (IMP)my_cell_set_spec);
				if (orig_cell_set_spec == NULL) orig_cell_set_spec = (void (*)(id, SEL, id, id))prev;
			} else if (strcmp(sel, "_setCellularDataSwitch:") == 0 || strcmp(sel, "setCellularDataSwitch:") == 0) {
				continue;
			} else {
				continue;
			}
			hooked++;
			say("Settings: -[%s %s] answered here", name, sel);
		}
		free(methods);
	}
	free(classes);
	say("Settings: the cellular pane's classes looked at: %u method(s) answered here", hooked);
}

static id (*orig_read_pref)(id, SEL, id);
static id
my_read_pref(id self, SEL _cmd, id specifier)
{
	if (is_data_switch(spec_selector(specifier, "getter")) && is_switch_specifier(specifier)) {
		return @(data_switch_on());
	}
	return orig_read_pref(self, _cmd, specifier);
}
static void
my_spec_set(id self, SEL _cmd, id value, id specifier)
{
	if (sim2_present()) {
		int target_sim = extract_sim_slot_from_obj(value);
		if (target_sim == 0 && [value isKindOfClass:[NSNumber class]]) {
			long iv = [value integerValue];
			if (iv == 0) target_sim = 1;
			else if (iv == 1) target_sim = 2;
		}
		say("Settings: dual-SIM _setCellularDataEnabled: valCls=%s val=%.80s -> target_sim=%d",
		    value ? object_getClassName(value) : "nil",
		    value ? [[value description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String : "nil",
		    target_sim);
		if (target_sim == 1 || target_sim == 2) {
			if (!data_switch_on()) {
				data_switch_set(YES, "Settings Dual-SIM Cellular Data -> ON");
			}
			kernel_data_sim_set(target_sim, "Settings Dual-SIM _setCellularDataEnabled");
			refresh_plan_items();
		} else {
			data_switch_set(NO, "Settings Dual-SIM Cellular Data -> OFF");
		}
	} else if (![value respondsToSelector:@selector(boolValue)]) {
		say("Settings' Cellular Data switch: flipped to %s: not a yes or no, nothing changed", [[value description] UTF8String] ?: "nil");
	} else {
		BOOL on = [value boolValue];

		data_switch_set(on, on ? "Settings' Cellular Data switch: on" : "Settings' Cellular Data switch: off");
	}
	id host = [self respondsToSelector:sel_registerName("hostController")] ?
	    ((id (*)(id, SEL))objc_msgSend)(self, sel_registerName("hostController")) : nil;
	if (host != nil && [host respondsToSelector:sel_registerName("reloadSpecifier:")]) {
		dispatch_async(dispatch_get_main_queue(), ^{
			((void (*)(id, SEL, id))objc_msgSend)(host, sel_registerName("reloadSpecifier:"), self);
		});
	}
}

/*
 * (2026-11-24, user: Settings > About said "Carrier: Not Available" -- "can it actually detect my carrier? I don't wanna just
 * replace the text") The operator's name as the MODEM gives it: the kernel asks it (QMI NAS Get PLMN Name: the SIM's service
 * provider name, else the network's) for the network it is registered on, and publishes it as kern.hakios.cellular_operator.
 * CoreTelephonyClient's operator-name questions (which go to CommCenter, absent here) are answered with it; with no name
 * yet (not registered), the original asks as before.
 */
static NSString *
modem_operator(void)
{
	char name[64] = "";
	size_t n = sizeof(name) - 1;

	if (sysctlbyname("kern.hakios.cellular_operator", name, &n, NULL, 0) != 0 || name[0] == 0) {
		return nil;
	}
	return [NSString stringWithUTF8String:name];
}

static void (*orig_copy_operator)(id, SEL, id, id);
static void (*orig_copy_localized_operator)(id, SEL, id, id);
static void (*orig_copy_abbreviated_operator)(id, SEL, id, id);
static id (*orig_get_operator)(id, SEL, id, id *);
static id (*orig_get_localized_operator)(id, SEL, id, id *);

static void
answer_operator(SEL _cmd, void (*orig)(id, SEL, id, id), id self, id context, void (^completion)(id, id))
{
	NSString *name = modem_operator();
	static int said_op;

	if (said_op++ < 6) {
		say("%s -> %s", sel_getName(_cmd), name ? name.UTF8String : "(none: CommCenter asked)");
	}
	if (name == nil || completion == nil) {
		orig(self, _cmd, context, completion);
		return;
	}
	void (^later)(id, id) = [completion copy];
	dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
		later(name, nil);
		[later release];
	});
}

static void my_copy_operator(id self, SEL _cmd, id c, id done) { answer_operator(_cmd, orig_copy_operator, self, c, done); }
static void my_copy_localized_operator(id self, SEL _cmd, id c, id done) { answer_operator(_cmd, orig_copy_localized_operator, self, c, done); }
static void my_copy_abbreviated_operator(id self, SEL _cmd, id c, id done) { answer_operator(_cmd, orig_copy_abbreviated_operator, self, c, done); }

static id
my_get_operator(id self, SEL _cmd, id c, id *error)
{
	NSString *name = modem_operator();

	say("%s -> %s", sel_getName(_cmd), name ? name.UTF8String : "(none: CommCenter asked)");
	if (name == nil) return orig_get_operator(self, _cmd, c, error);
	if (error) *error = nil;
	return name;
}

static id
my_get_localized_operator(id self, SEL _cmd, id c, id *error)
{
	NSString *name = modem_operator();

	say("%s -> %s", sel_getName(_cmd), name ? name.UTF8String : "(none: CommCenter asked)");
	if (name == nil) return orig_get_localized_operator(self, _cmd, c, error);
	if (error) *error = nil;
	return name;
}

/*
 * (2026-11-24) Settings > About's "Carrier" (AboutSettings.bundle) reads PSUICoreTelephonyCarrierBundleCache's carrierName: /
 * carrierBundleVersion: and PSUICoreTelephonyRegistrationCache's localizedOperatorName: (SettingsCellularUI), filled by
 * CommCenter -- absent: "Not Available". Found here as CommCenter finds it: the carrier bundle of the network the modem is
 * registered on (kern.hakios.cellular_mcc/mnc) -- /System/Library/Carrier Bundles/iPhone/<x>.bundle whose carrier.plist
 * SupportedSIMs has "MCCMNC"; of several (an MVNO shares its network's code: Swisscom_Wingo_ch, ...) the one whose CarrierName
 * is the SIM's own name (kern.hakios.cellular_operator, from the modem), else the shortest bundle name. Its CarrierName and
 * Info.plist CFBundleVersion (Swisscom_ch: "Swisscom" 72.0.1) are the answers. Looked up once, in the background.
 */
static NSString *bundle_carrier_name, *bundle_carrier_version;

static int
kernel_int(const char *name)
{
	int v = 0;
	size_t n = sizeof(v);

	return sysctlbyname(name, &v, &n, NULL, 0) == 0 ? v : 0;
}

static void
find_carrier_bundle(void)
{
	NSString *root = @"/System/Library/Carrier Bundles/iPhone";
	int mcc = 0, mnc = 0;

	for (int tries = 0; tries < 60 && (mcc = kernel_int("kern.hakios.cellular_mcc")) == 0; tries++) {
		sleep(2);       /* (not registered yet) */
	}
	mnc = kernel_int("kern.hakios.cellular_mnc");
	if (mcc == 0) {
		say("carrier bundle: no network from the modem");
		return;
	}
	NSArray *codes = @[ [NSString stringWithFormat:@"%03d%02d", mcc, mnc], [NSString stringWithFormat:@"%03d%03d", mcc, mnc] ];
	NSString *sim = modem_operator();
	/* (the answer kept for the next launch: About asked before the scan of 671 bundles was through, 11-24) */
	NSString *cache = @"/var/mobile/Library/Caches/com.hakios.carrier-bundle.plist";
	NSString *key = [NSString stringWithFormat:@"%@ %@", codes[0], sim ?: @""];
	NSDictionary *kept = [NSDictionary dictionaryWithContentsOfFile:cache];
	if ([kept[@"key"] isEqual:key] && [kept[@"name"] isKindOfClass:[NSString class]]) {
		bundle_carrier_version = [kept[@"version"] copy];
		bundle_carrier_name = [kept[@"name"] copy];
		say("carrier bundle for %s: kept from the last launch -- \"%s\" %s", [codes[0] UTF8String], bundle_carrier_name.UTF8String,
		    bundle_carrier_version ? bundle_carrier_version.UTF8String : "");
		return;
	}
	NSString *best = nil, *best_name = nil;
	unsigned seen = 0;

	for (NSString *b in [[NSFileManager defaultManager] contentsOfDirectoryAtPath:root error:NULL]) @autoreleasepool {
		if (![b hasSuffix:@".bundle"]) continue;
		NSDictionary *c = [NSDictionary dictionaryWithContentsOfFile:[NSString stringWithFormat:@"%@/%@/carrier.plist", root, b]];
		NSArray *sims = [c[@"SupportedSIMs"] isKindOfClass:[NSArray class]] ? c[@"SupportedSIMs"] : nil;
		BOOL ours = NO;

		seen += c != nil;
		for (NSString *code in codes) ours = ours || [sims containsObject:code];
		if (!ours) continue;
		NSString *name = [c[@"CarrierName"] isKindOfClass:[NSString class]] ? c[@"CarrierName"] : nil;
		BOOL named = sim != nil && name != nil && [name caseInsensitiveCompare:sim] == NSOrderedSame;
		BOOL best_named = sim != nil && best_name != nil && [best_name caseInsensitiveCompare:sim] == NSOrderedSame;

		if (best == nil || (named && !best_named) || (named == best_named && b.length < best.length)) {
			best = b;               /* (the directory listing outlives this pool) */
			[best_name release];    /* (the plist does not: kept by hand, no ARC here) */
			best_name = [name retain];
		}
	}
	[best_name autorelease];
	if (best == nil) {
		say("carrier bundle: none of %u lists %s (SIM \"%s\")", seen, [codes[0] UTF8String], sim ? sim.UTF8String : "");
		return;
	}
	NSDictionary *info = [NSDictionary dictionaryWithContentsOfFile:[NSString stringWithFormat:@"%@/%@/Info.plist", root, best]];
	bundle_carrier_version = [info[@"CFBundleVersion"] copy];
	bundle_carrier_name = [(best_name ?: sim) copy];
	[@{ @"key": key, @"name": bundle_carrier_name, @"version": bundle_carrier_version ?: @"", @"bundle": best }
	    writeToFile:cache atomically:YES];
	say("carrier bundle for %s (SIM \"%s\"): %s -- \"%s\" %s", [codes[0] UTF8String], sim ? sim.UTF8String : "", best.UTF8String,
	    bundle_carrier_name ? bundle_carrier_name.UTF8String : "", bundle_carrier_version ? bundle_carrier_version.UTF8String : "");
}

static id (*orig_cache_carrier_name)(id, SEL, id);
static id (*orig_cache_bundle_version)(id, SEL, id);
static id (*orig_reg_operator_name)(id, SEL, id);

static id
my_cache_carrier_name(id self, SEL _cmd, id context)
{
	id theirs = orig_cache_carrier_name(self, _cmd, context);
	NSString *mine = bundle_carrier_name ?: modem_operator();
	static int said_cn;

	if (said_cn++ < 4) say("About: carrierName: CommCenter's %s, ours %s", theirs ? [[theirs description] UTF8String] : "nil",
	    mine ? mine.UTF8String : "nil");
	return mine ?: theirs;
}

static id
my_cache_bundle_version(id self, SEL _cmd, id context)
{
	id theirs = orig_cache_bundle_version(self, _cmd, context);
	static int said_bv;

	if (said_bv++ < 4) say("About: carrierBundleVersion: CommCenter's %s, ours %s", theirs ? [[theirs description] UTF8String] : "nil",
	    bundle_carrier_version ? bundle_carrier_version.UTF8String : "nil");
	return bundle_carrier_version ?: theirs;
}

static id
my_reg_operator_name(id self, SEL _cmd, id context)
{
	id theirs = orig_reg_operator_name(self, _cmd, context);
	NSString *mine = modem_operator();

	return mine ?: theirs;
}

static BOOL done_about;

static id (*orig_sim_status)(id, SEL, id);
static BOOL (*orig_should_show_sim)(id, SEL, id);

/* the second line's SIM status: "not inserted" (CoreTelephony's own constant) */
static id
my_sim_status(id self, SEL _cmd, id context)
{
	static int said;
	id r;

	if (is_slot2_ctx(context)) {
		const char *sym = sim2_present() ? "kCTSIMSupportSIMStatusReady" : "kCTSIMSupportSIMStatusNotInserted";
		NSString **st = (NSString **)dlsym(RTLD_DEFAULT, sym);

		r = (st != NULL && *st != nil) ? *st : @(sym);
		if (said++ < 6) say("About/Cellular: SIM status of line 2: %s", [r UTF8String]);
		return r;
	}
	r = orig_sim_status(self, _cmd, context);
	if (r == nil && context != nil) {
		NSString **st = (NSString **)dlsym(RTLD_DEFAULT, "kCTSIMSupportSIMStatusReady");
		r = (st != NULL && *st != nil) ? *st : @"kCTSIMSupportSIMStatusReady";
	}
	if (said++ < 6) say("About/Cellular: SIM status of line 1: %s", r ? [[r description] UTF8String] : "nil");
	return r;
}

static BOOL
my_should_show_sim(id self, SEL _cmd, id context)
{
	static int said;
	BOOL r = orig_should_show_sim(self, _cmd, context);

	if (said++ < 8) say("About: shouldShowSIMSpecifier: for %s -> %s%s", is_slot2_ctx(context) ? "line 2" : "line 1",
	    r ? "YES" : "NO", !r && context != nil ? " (answered YES)" : "");
	return r || context != nil;
}

/* the empty second line's SIM hardware, for the About page: type 2, so its box is titled "Available SIM" */
static id (*orig_sim_hw)(id, SEL, id, id *);

static id
my_sim_hw(id self, SEL _cmd, id context, id *error)
{
	static int said;
	Class cls;

	if (is_slot2_ctx(context) && (sim2_present() || from_about(__builtin_return_address(0))) &&
	    (cls = objc_getClass("CTSimHardwareInfo")) != Nil) {
		id info = [[[cls alloc] init] autorelease];
		NSNumber *hwtype = sim2_present() ? @1 : @2;

		@try {
			[info setValue:hwtype forKey:@"hardwareType"];
		} @catch (NSException *e) {
			if (said++ < 2) say("About: CTSimHardwareInfo.hardwareType: %s", e.name.UTF8String);
			return orig_sim_hw(self, _cmd, context, error);
		}
		if (error != NULL) *error = nil;
		if (said++ < 2) say("About: SIM hardware of the second line answered (type %ld)", (long)[hwtype integerValue]);
		return info;
	}
	return orig_sim_hw(self, _cmd, context, error);
}

/* the equipment-info cache's line count, as the About page asks it: 2 when the second IMEI is known */
static unsigned long (*orig_me_length)(id, SEL);

static unsigned long
my_me_length(id self, SEL _cmd)
{
	static int said;
	unsigned long r = orig_me_length(self, _cmd);
	BOOL mine = r < 2 && from_about(__builtin_return_address(0)) && kernel_string("kern.hakios.cellular_imei2") != nil;

	if (said++ < 6) say("About: -[%s mobileEquipmentInfoLength] -> %lu%s", object_getClassName(self), r, mine ? " (answered 2)" : "");
	return mine ? 2 : r;
}

static void
hook_about_page(void)
{
	static BOOL done_cache, done_page;
	Class cache = objc_getClass("PSSimStatusCache"), page = objc_getClass("PSGAboutDataSource");

	if (!done_cache && cache != Nil) {
		done_cache = YES;
		hook_one(cache, "simStatus:", "@24@0:8@16", (IMP)my_sim_status, (IMP *)&orig_sim_status);
	}
	static BOOL done_hw;
	Class ctc = objc_getClass("CoreTelephonyClient");
	if (!done_hw && ctc != Nil) {
		done_hw = YES;
		hook_one(ctc, "getSimHardwareInfo:error:", "@32@0:8@16^@24", (IMP)my_sim_hw, (IMP *)&orig_sim_hw);
	}
	if (!done_page && page != Nil) {
		done_page = YES;
		hook_one(page, "shouldShowSIMSpecifier:", "B24@0:8@16", (IMP)my_should_show_sim, (IMP *)&orig_should_show_sim);
	}
	/* whichever Settings cache class has the equipment-info line count (found by name, hooked once) */
	static BOOL done_len;
	static const char *const caches[] = { "PSUICoreTelephonySubscriberCache", "PSUICoreTelephonyCarrierBundleCache",
	    "PSUICoreTelephonyRegistrationCache", "PSSimStatusCache", "PSUICoreTelephonyCallCache" };
	for (unsigned i = 0; !done_len && i < sizeof(caches) / sizeof(caches[0]); i++) {
		Class c = objc_getClass(caches[i]);
		Method m = c != Nil ? class_getInstanceMethod(c, sel_registerName("mobileEquipmentInfoLength")) : NULL;

		if (m != NULL && strchr("QqLl", (method_getTypeEncoding(m) ?: "@")[0]) != NULL) {
			done_len = YES;
			say("About: mobileEquipmentInfoLength is in %s (%s)", caches[i], method_getTypeEncoding(m) ?: "?");
			hook_one(c, "mobileEquipmentInfoLength", method_getTypeEncoding(m) ?: "Q16@0:8", (IMP)my_me_length,
			    (IMP *)&orig_me_length);
		}
	}
}

static void
hook_about_caches(void)
{
	Class bundle = objc_getClass("PSUICoreTelephonyCarrierBundleCache");
	Class reg = objc_getClass("PSUICoreTelephonyRegistrationCache");

	if (done_about || bundle == Nil || reg == Nil) {
		return;
	}
	done_about = YES;
	hook_one(bundle, "carrierName:", "@24@0:8@16", (IMP)my_cache_carrier_name, (IMP *)&orig_cache_carrier_name);
	hook_one(bundle, "carrierBundleVersion:", "@24@0:8@16", (IMP)my_cache_bundle_version, (IMP *)&orig_cache_bundle_version);
	hook_one(reg, "localizedOperatorName:", "@24@0:8@16", (IMP)my_reg_operator_name, (IMP *)&orig_reg_operator_name);
}

static void
hook_operator_name(Class cls)
{
	hook_one(cls, "copyOperatorName:completion:", "v32@0:8@16@?24", (IMP)my_copy_operator, (IMP *)&orig_copy_operator);
	hook_one(cls, "copyLocalizedOperatorName:completion:", "v32@0:8@16@?24", (IMP)my_copy_localized_operator,
	    (IMP *)&orig_copy_localized_operator);
	hook_one(cls, "copyAbbreviatedOperatorName:completion:", "v32@0:8@16@?24", (IMP)my_copy_abbreviated_operator,
	    (IMP *)&orig_copy_abbreviated_operator);
	hook_one(cls, "getOperatorName:error:", "@32@0:8@16^@24", (IMP)my_get_operator, (IMP *)&orig_get_operator);
	hook_one(cls, "getLocalizedOperatorName:error:", "@32@0:8@16^@24", (IMP)my_get_localized_operator,
	    (IMP *)&orig_get_localized_operator);
}

static id hakios_plan1, hakios_plan2;

static id
make_plan_item_slot(int slot)
{
	Class cls = objc_getClass("CTCellularPlanItem");
	if (cls == Nil) return nil;
	NSString *iccid = (slot == 2)
	    ? kernel_string_for("kern.hakios.cellular_iccid2", @"89860000000000000002")
	    : kernel_string_for("kern.hakios.cellular_iccid", @"89860000000000000001");
	NSString *op = (slot == 2)
	    ? kernel_string_for("kern.hakios.cellular_sim2_operator", @"SIM 2")
	    : kernel_string_for("kern.hakios.cellular_operator", @"SIM 1");
	id ctx = (slot == 2) ? second_context() : the_context;
	id uuidObj = (ctx != nil && [ctx respondsToSelector:@selector(uuid)]) ? [ctx performSelector:@selector(uuid)] : nil;
	NSString *uuidStr = [uuidObj respondsToSelector:@selector(UUIDString)]
	    ? [uuidObj UUIDString]
	    : (slot == 2 ? @"00000000-0000-0000-0000-000000000002" : @"00000000-0000-0000-0000-000000000001");
	NSString *labelStr = (slot == 2) ? @"副号" : @"主号";
	id userLabel = nil;
	Class ulCls = objc_getClass("CTUserLabel");
	if (ulCls != Nil) {
		@try {
			SEL initUL = sel_registerName("initWithKey:label:labelId:");
			SEL initL = sel_registerName("initWithLabel:");
			if ([ulCls instancesRespondToSelector:initUL]) {
				userLabel = ((id (*)(id, SEL, id, id, id))objc_msgSend)([ulCls alloc], initUL,
				    (slot == 2 ? @"__kCTUserLabelSecondary" : @"__kCTUserLabelPrimary"),
				    labelStr, (slot == 2 ? @"hakios-sim-2" : @"hakios-sim-1"));
			} else if ([ulCls instancesRespondToSelector:initL]) {
				userLabel = ((id (*)(id, SEL, id))objc_msgSend)([ulCls alloc], initL, labelStr);
			}
		} @catch (NSException *e) {
			userLabel = nil;
		}
	}
	id item = nil;
	SEL initIccid = sel_registerName("initWithIccid:uuid:name:phoneNumber:cachedPhoneNumber:label:"
	    "isLocalTransferToeSIMSupported:isTransferred:transferredStatus:transferredToDeviceDisplayName:"
	    "supportedTransferOption:settingsMode:");
	if ([cls instancesRespondToSelector:initIccid]) {
		@try {
			typedef id (*init_fn)(id, SEL, id, id, id, id, id, id, BOOL, BOOL, long long, id, unsigned long long, long long);
			item = ((init_fn)objc_msgSend)([cls alloc], initIccid, iccid, uuidStr, op, @"", @"", userLabel, NO, NO, 0, nil, 0, 0);
		} @catch (NSException *e) {
			say("Settings: CTCellularPlanItem initWithIccid exception: %.160s", e.reason.UTF8String ?: "?");
			item = nil;
		}
	}
	if (item == nil) item = [[cls alloc] init];
	if (item == nil) return nil;
	int dsim = kernel_data_sim();
	int vsim = kernel_voice_sim();
	NSString *pnum = kernel_string_for(slot == 2 ? "kern.hakios.cellular_sim2_number" : "kern.hakios.cellular_sim1_number", @"");
	set_typed(item, "_iccid", @"iccid", iccid);
	set_typed(item, "_uuid", @"uuid", uuidStr);
	set_typed(item, "_name", @"name", op);
	set_typed(item, "_label", @"label", labelStr);
	if (pnum.length > 0) set_typed(item, "_phoneNumber", @"phoneNumber", pnum);
	if (userLabel != nil) set_typed(item, "_userLabel", @"userLabel", userLabel);
	if ([item respondsToSelector:@selector(setIsSelectable:)]) ((void (*)(id, SEL, BOOL))objc_msgSend)(item, @selector(setIsSelectable:), YES);
	if ([item respondsToSelector:@selector(setShouldDisplay:)]) ((void (*)(id, SEL, BOOL))objc_msgSend)(item, @selector(setShouldDisplay:), YES);
	if ([item respondsToSelector:@selector(setShouldAppearDisabled:)]) ((void (*)(id, SEL, BOOL))objc_msgSend)(item, @selector(setShouldAppearDisabled:), NO);
	if ([item respondsToSelector:@selector(setIsSimStateValid:)]) ((void (*)(id, SEL, BOOL))objc_msgSend)(item, @selector(setIsSimStateValid:), YES);
	if ([item respondsToSelector:@selector(setIsActiveDataPlan:)]) ((void (*)(id, SEL, BOOL))objc_msgSend)(item, @selector(setIsActiveDataPlan:), (dsim == slot));
	/* CRITICAL: CTCellularPlanItem.isSelected = "Turn On This Line" (enabled SIM), NOT active data SIM! */
	if ([item respondsToSelector:@selector(setIsSelectedOverride:)]) ((void (*)(id, SEL, id))objc_msgSend)(item, @selector(setIsSelectedOverride:), @YES);
	if ([item respondsToSelector:@selector(setIsDefaultVoice:)]) ((void (*)(id, SEL, BOOL))objc_msgSend)(item, @selector(setIsDefaultVoice:), (vsim == slot));
	if ([item respondsToSelector:@selector(setStatus:)]) ((void (*)(id, SEL, int))objc_msgSend)(item, @selector(setStatus:), 0);
	return item;
}

static void
refresh_plan_items(void)
{
	make_subscription();
	int dsim = kernel_data_sim();
	int vsim = kernel_voice_sim();
	if (the_context != nil) {
		if ([the_context respondsToSelector:@selector(setUserDataPreferred:)]) kvc_try(the_context, @"userDataPreferred", @(dsim == 1));
		if ([the_context respondsToSelector:@selector(setUserDefaultVoice:)]) kvc_try(the_context, @"userDefaultVoice", @(vsim == 1));
		NSString *n1 = kernel_string_for("kern.hakios.cellular_sim1_number", nil);
		if (n1.length > 0 && [the_context respondsToSelector:@selector(setPhoneNumber:)]) kvc_try(the_context, @"phoneNumber", n1);
	}
	if (hakios_plan1 == nil) hakios_plan1 = make_plan_item_slot(1);
	if (hakios_plan1 != nil) {
		NSString *op1 = kernel_string_for("kern.hakios.cellular_operator", @"SIM 1");
		@try {
			id cur = [hakios_plan1 valueForKey:@"name"];
			if (![cur isEqualToString:op1]) [hakios_plan1 setValue:op1 forKey:@"name"];
		} @catch (NSException *e) {}
		if ([hakios_plan1 respondsToSelector:@selector(setIsActiveDataPlan:)])
			((void (*)(id, SEL, BOOL))objc_msgSend)(hakios_plan1, @selector(setIsActiveDataPlan:), (dsim == 1));
		if ([hakios_plan1 respondsToSelector:@selector(setIsSelectedOverride:)])
			((void (*)(id, SEL, id))objc_msgSend)(hakios_plan1, @selector(setIsSelectedOverride:), @YES);
		if ([hakios_plan1 respondsToSelector:@selector(setIsDefaultVoice:)])
			((void (*)(id, SEL, BOOL))objc_msgSend)(hakios_plan1, @selector(setIsDefaultVoice:), (vsim == 1));
		if ([hakios_plan1 respondsToSelector:@selector(setShouldAppearDisabled:)])
			((void (*)(id, SEL, BOOL))objc_msgSend)(hakios_plan1, @selector(setShouldAppearDisabled:), NO);
	}
	if (sim2_present()) {
		(void)second_context(); /* refreshes userDataPreferred / userDefaultVoice / phoneNumber */
		if (hakios_plan2 == nil) hakios_plan2 = make_plan_item_slot(2);
		if (hakios_plan2 != nil) {
			NSString *op2 = kernel_string_for("kern.hakios.cellular_sim2_operator", @"SIM 2");
			@try {
				id cur = [hakios_plan2 valueForKey:@"name"];
				if (![cur isEqualToString:op2]) [hakios_plan2 setValue:op2 forKey:@"name"];
			} @catch (NSException *e) {}
			if ([hakios_plan2 respondsToSelector:@selector(setIsActiveDataPlan:)])
				((void (*)(id, SEL, BOOL))objc_msgSend)(hakios_plan2, @selector(setIsActiveDataPlan:), (dsim == 2));
			if ([hakios_plan2 respondsToSelector:@selector(setIsSelectedOverride:)])
				((void (*)(id, SEL, id))objc_msgSend)(hakios_plan2, @selector(setIsSelectedOverride:), @YES);
			if ([hakios_plan2 respondsToSelector:@selector(setIsDefaultVoice:)])
				((void (*)(id, SEL, BOOL))objc_msgSend)(hakios_plan2, @selector(setIsDefaultVoice:), (vsim == 2));
			if ([hakios_plan2 respondsToSelector:@selector(setShouldAppearDisabled:)])
				((void (*)(id, SEL, BOOL))objc_msgSend)(hakios_plan2, @selector(setShouldAppearDisabled:), NO);
		}
	}
}

static id
my_plan_items(id self, SEL _cmd)
{
	refresh_plan_items();
	NSMutableArray *arr = [NSMutableArray array];
	if (hakios_plan1 != nil) [arr addObject:hakios_plan1];
	if (sim2_present() && hakios_plan2 != nil) [arr addObject:hakios_plan2];
	return arr;
}

static id
my_selected_plan_item(id self, SEL _cmd)
{
	refresh_plan_items();
	return (kernel_data_sim() == 2 && sim2_present() && hakios_plan2 != nil) ? hakios_plan2 : hakios_plan1;
}

static void
my_set_selected_plan_item(id self, SEL _cmd, id item)
{
	refresh_plan_items();
	BOOL is2 = (item != nil && item == hakios_plan2);
	if (!is2 && item != nil && [item respondsToSelector:@selector(uuid)]) {
		NSString *u = [item performSelector:@selector(uuid)];
		if ([u isKindOfClass:[NSString class]] && [u hasSuffix:@"0002"]) is2 = YES;
	}
	say("Settings: PSUICellularPlanManagerCache %s -> SIM %d", sel_getName(_cmd), is2 ? 2 : 1);
	kernel_data_sim_set(is2 ? 2 : 1, "Settings Cellular Data SIM switch");
	refresh_plan_items();
}

static BOOL my_should_show_plan_sel(id self, SEL _cmd) { return sim2_present(); }

static id
my_ctx_for_plan_item(id self, SEL _cmd, id item, id cached)
{
	refresh_plan_items();
	BOOL is2 = (item != nil && item == hakios_plan2);
	if (!is2 && item != nil && [item respondsToSelector:@selector(uuid)]) {
		NSString *u = [item performSelector:@selector(uuid)];
		if ([u isKindOfClass:[NSString class]] && [u hasSuffix:@"0002"]) is2 = YES;
	}
	return (is2 && sim2_present() && second_context() != nil) ? second_context() : the_context;
}

static void
my_ctpm_select_data_comp(id self, SEL _cmd, id item, void (^completion)(BOOL, NSError *))
{
	int slot = extract_sim_slot_from_obj(item);
	say("Settings: CTCellularPlanManager %s -> SIM %d (item=%.120s)", sel_getName(_cmd), slot,
	    item ? [[item description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String : "nil");
	if (slot == 1 || slot == 2) {
		if (!data_switch_on()) data_switch_set(YES, "CTCellularPlanManager data SIM enabled");
		kernel_data_sim_set(slot, "CTCellularPlanManager didSelectPlanForData");
		refresh_plan_items();
	}
	if (completion != nil) {
		void (^cb)(BOOL, NSError *) = [completion copy];
		dispatch_async(dispatch_get_main_queue(), ^{
			cb(YES, nil);
			[cb release];
		});
	}
}

static id
my_ctpm_select_data(id self, SEL _cmd, id item)
{
	int slot = extract_sim_slot_from_obj(item);
	say("Settings: CTCellularPlanManager %s -> SIM %d", sel_getName(_cmd), slot);
	if (slot == 1 || slot == 2) {
		if (!data_switch_on()) data_switch_set(YES, "CTCellularPlanManager data SIM enabled");
		kernel_data_sim_set(slot, "CTCellularPlanManager didSelectPlanForData");
		refresh_plan_items();
	}
	return nil;
}

static void
my_ctpm_select_enable_comp(id self, SEL _cmd, id item, BOOL enable, void (^completion)(BOOL, NSError *))
{
	int slot = extract_sim_slot_from_obj(item);
	say("Settings: CTCellularPlanManager %s -> SIM %d enable=%d", sel_getName(_cmd), slot, enable ? 1 : 0);
	if (enable && (slot == 1 || slot == 2)) {
		if (!data_switch_on()) data_switch_set(YES, "CTCellularPlanManager data SIM enabled");
		kernel_data_sim_set(slot, "CTCellularPlanManager didSelectPlanItem");
		refresh_plan_items();
	}
	if (completion != nil) {
		void (^cb)(BOOL, NSError *) = [completion copy];
		dispatch_async(dispatch_get_main_queue(), ^{
			cb(YES, nil);
			[cb release];
		});
	}
}

static void (*orig_plan_list_select)(id, SEL, id);
static void
my_plan_list_select(id self, SEL _cmd, id spec)
{
	int slot = extract_sim_slot_from_obj(spec);
	say("Settings: PSUICellularDataPlanListGroup %s -> SIM %d spec=%.120s", sel_getName(_cmd), slot,
	    spec ? [[spec description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String : "nil");
	if (slot == 1 || slot == 2) {
		if (!data_switch_on()) data_switch_set(YES, "PSUICellularDataPlanListGroup enabled");
		kernel_data_sim_set(slot, "PSUICellularDataPlanListGroup selectPlanWithSpecifier");
		refresh_plan_items();
	}
	if (orig_plan_list_select != NULL) orig_plan_list_select(self, _cmd, spec);
}

static void (*orig_data_items_did_select)(id, SEL, id, id);
static void
my_data_items_did_select(id self, SEL _cmd, id tableView, id indexPath)
{
	static int dumped_specs;
	if (dumped_specs++ < 2 && [self respondsToSelector:sel_registerName("specifiers")]) {
		NSArray *sp = ((id (*)(id, SEL))objc_msgSend)(self, sel_registerName("specifiers"));
		if ([sp isKindOfClass:[NSArray class]]) {
			NSMutableArray *parts = [NSMutableArray array];
			for (id s in sp) {
				id i = [s respondsToSelector:@selector(identifier)] ? [s performSelector:@selector(identifier)] : @"?";
				id n = [s respondsToSelector:@selector(name)] ? [s performSelector:@selector(name)] : @"?";
				id v = [s respondsToSelector:@selector(values)] ? [s performSelector:@selector(values)] : nil;
				[parts addObject:[NSString stringWithFormat:@"[id=%@ name=%@ vals=%@]", i, n, v ?: @"-"]];
			}
			say("Settings: PSUICellularDataListItemsController specifiers: %.300s", [[parts componentsJoinedByString:@" "] UTF8String]);
		}
	}
	id spec = nil;
	if ([self respondsToSelector:sel_registerName("specifierAtIndexPath:")]) {
		spec = ((id (*)(id, SEL, id))objc_msgSend)(self, sel_registerName("specifierAtIndexPath:"), indexPath);
	}
	NSString *sname = (spec != nil && [spec respondsToSelector:@selector(name)]) ? [spec performSelector:@selector(name)] : nil;
	NSString *sid = (spec != nil && [spec respondsToSelector:@selector(identifier)]) ? [spec performSelector:@selector(identifier)] : nil;
	int slot = 0;
	BOOL is_off = NO;
	if ([sid isEqualToString:@"0"]) {
		slot = 1;
	} else if ([sid isEqualToString:@"1"]) {
		slot = 2;
	} else if ([sid isEqualToString:@"OFF"] || [sid isEqualToString:@"-1"] || [sid isEqualToString:@"2"] ||
	    [sname isEqualToString:@"Off"] || [sname isEqualToString:@"关闭"]) {
		is_off = YES;
	} else {
		slot = extract_sim_slot_from_obj(spec);
	}
	say("Settings: PSUICellularDataListItemsController didSelectRow row=%ld slot=%d off=%d id=%s name=%s",
	    indexPath ? (long)[indexPath row] : -1L, slot, is_off ? 1 : 0,
	    sid ? sid.UTF8String : "nil", sname ? sname.UTF8String : "nil");
	if (is_off) {
		data_switch_set(NO, "Settings Cellular Data list -> Off");
	} else if (slot == 1 || slot == 2) {
		if (!data_switch_on()) data_switch_set(YES, "Settings Cellular Data list enabled");
		kernel_data_sim_set(slot, "Settings PSUICellularDataListItemsController didSelectRow");
		refresh_plan_items();
	}
	if (orig_data_items_did_select != NULL) {
		orig_data_items_did_select(self, _cmd, tableView, indexPath);
	}
	if ([self respondsToSelector:sel_registerName("reloadSpecifiers")]) {
		dispatch_async(dispatch_get_main_queue(), ^{
			((void (*)(id, SEL))objc_msgSend)(self, sel_registerName("reloadSpecifiers"));
		});
	}
}

static void
my_ctpm_select_voice_comp(id self, SEL _cmd, id item, void (^completion)(BOOL, NSError *))
{
	int slot = extract_sim_slot_from_obj(item);
	say("Settings: CTCellularPlanManager %s -> SIM %d", sel_getName(_cmd), slot);
	if (slot == 1 || slot == 2) {
		kernel_voice_sim_set(slot, "CTCellularPlanManager didSelectPlanForDefaultVoice");
		refresh_plan_items();
	}
	if (completion != nil) {
		void (^cb)(BOOL, NSError *) = [completion copy];
		dispatch_async(dispatch_get_main_queue(), ^{
			cb(YES, nil);
			[cb release];
		});
	}
}

static id
my_default_voice_line_get(id self, SEL _cmd, id spec)
{
	return @(kernel_voice_sim() == 2 && sim2_present() ? 1 : 0);
}

static void (*orig_default_voice_line_set)(id, SEL, id, id);
static void
my_default_voice_line_set(id self, SEL _cmd, id val, id spec)
{
	int slot = 0;
	if ([val isKindOfClass:[NSNumber class]]) {
		long iv = [val integerValue];
		if (iv == 0) slot = 1;
		else if (iv == 1) slot = 2;
	} else {
		slot = extract_sim_slot_from_obj(val);
	}
	say("Settings: PSUIDefaultVoiceLineSpecifier setDefaultVoiceLine -> SIM %d (val=%s)",
	    slot, val ? [[val description] UTF8String] : "nil");
	if (slot == 1 || slot == 2) {
		kernel_voice_sim_set(slot, "PSUIDefaultVoiceLineSpecifier setDefaultVoiceLine");
		refresh_plan_items();
	}
	if (orig_default_voice_line_set != NULL) {
		orig_default_voice_line_set(self, _cmd, val, spec);
	}
}

static id (*orig_data_items_specifiers)(id, SEL);
static id
my_data_items_specifiers(id self, SEL _cmd)
{
	refresh_plan_items();
	id res = orig_data_items_specifiers ? orig_data_items_specifiers(self, _cmd) : nil;
	if ([res isKindOfClass:[NSArray class]]) {
		for (id s in (NSArray *)res) {
			if ([s respondsToSelector:@selector(setProperty:forKey:)]) {
				((void (*)(id, SEL, id, id))objc_msgSend)(s, @selector(setProperty:forKey:), @YES, @"enabled");
			}
		}
	}
	return res;
}

static BOOL my_dual_sim_capable_and_plans(id self, SEL _cmd) { return sim2_present(); }

static void
try_hooks(void)
{
	Class cls;

	if (!done_detail && objc_getClass("PSCellularDataSettingsDetail") != Nil && objc_getClass("PSHotspotModeSettingsDetail") != Nil) {
		Class cell = object_getClass(objc_getClass("PSCellularDataSettingsDetail"));
		Class spot = object_getClass(objc_getClass("PSHotspotModeSettingsDetail"));
		done_detail = YES;
		hook_one(cell, "deviceSupportsCellularData", "B16@0:8", (IMP)my_supports, NULL);
		hook_one(spot, "deviceSupportsPersonalHotspot", "B16@0:8", (IMP)my_supports, NULL);
		hook_one(cell, "isEnabled", "B16@0:8", (IMP)my_detail_enabled, NULL);
		hook_one(cell, "setEnabled:", "v20@0:8B16", (IMP)my_detail_set, NULL);
	}
	static BOOL done_force;
	if (!done_force && objc_getClass("PSSpecifier") != Nil && objc_getClass("PSTableCell") != Nil) {
		done_force = YES;
		hook_one(objc_getClass("PSSpecifier"), "setProperty:forKey:", "v32@0:8@16@24", (IMP)my_set_property,
		    (IMP *)&orig_set_property);
		hook_one(objc_getClass("PSTableCell"), "setCellEnabled:", "v20@0:8B16", (IMP)my_cell_enabled, (IMP *)&orig_cell_enabled);
	}
	if (!done_tether && (cls = objc_getClass("PSSystemConfigurationDynamicStoreNETRBWatcher")) != Nil) {
		done_tether = YES;
		hook_one(cls, "shouldShowTethering", "B16@0:8", (IMP)ret_yes, NULL);
	}
	/* the "CELLULAR DATA" section of per-app usage: it waits on dataUsageForLastPeriods:completion:, which nothing
	 * answers, and spins forever (user, 1.3) -- not built at all now */
	if (!done_usage && (cls = objc_getClass("PSUICellularController")) != Nil) {
		done_usage = YES;
		list_once("PSUICellularController");
		hook_one(cls, "setUpAppUsageGroup:", "v24@0:8@16", (IMP)noop_arg, NULL);
		if (class_getInstanceMethod(cls, sel_registerName("deviceIsDualSIMCapableAndPlansExist")) != NULL) {
			hook_one(cls, "deviceIsDualSIMCapableAndPlansExist", "B16@0:8", (IMP)my_dual_sim_capable_and_plans, NULL);
		}
	}
	static BOOL done_plan_cache;
	if (!done_plan_cache && (cls = objc_getClass("PSUICellularPlanManagerCache")) != Nil) {
		done_plan_cache = YES;
		list_once("PSUICellularPlanManagerCache");
		list_once("CTCellularPlanItem");
		if (class_getInstanceMethod(cls, sel_registerName("isMultipleDataPlanSupportAvailable")) != NULL) {
			hook_one(cls, "isMultipleDataPlanSupportAvailable", "B16@0:8", (IMP)ret_yes, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("isSelectedPlanActivating")) != NULL) {
			hook_one(cls, "isSelectedPlanActivating", "B16@0:8", (IMP)ret_no, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("hasSubscriptions")) != NULL) {
			hook_one(cls, "hasSubscriptions", "B16@0:8", (IMP)ret_yes, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("shouldShowPlanSelector")) != NULL) {
			hook_one(cls, "shouldShowPlanSelector", "B16@0:8", (IMP)my_should_show_plan_sel, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("planItems")) != NULL) {
			hook_one(cls, "planItems", "@16@0:8", (IMP)my_plan_items, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("selectedPlanItem")) != NULL) {
			hook_one(cls, "selectedPlanItem", "@16@0:8", (IMP)my_selected_plan_item, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("setSelectedPlanItem:")) != NULL) {
			hook_one(cls, "setSelectedPlanItem:", "v24@0:8@16", (IMP)my_set_selected_plan_item, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("setSelectedPlanItemForData:")) != NULL) {
			hook_one(cls, "setSelectedPlanItemForData:", "v24@0:8@16", (IMP)my_set_selected_plan_item, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("subscriptionContextForPlanItem:cachedSubscriptionContexts:")) != NULL) {
			hook_one(cls, "subscriptionContextForPlanItem:cachedSubscriptionContexts:", "@32@0:8@16@24", (IMP)my_ctx_for_plan_item, NULL);
		}
	}
	static BOOL done_ctpm;
	if (!done_ctpm && (cls = objc_getClass("CTCellularPlanManager")) != Nil) {
		done_ctpm = YES;
		Method m;
		if ((m = class_getInstanceMethod(cls, sel_registerName("didSelectPlanForData:completion:"))) != NULL) {
			hook_one(cls, "didSelectPlanForData:completion:", method_getTypeEncoding(m), (IMP)my_ctpm_select_data_comp, NULL);
		}
		if ((m = class_getInstanceMethod(cls, sel_registerName("didSelectPlanForData:"))) != NULL) {
			hook_one(cls, "didSelectPlanForData:", method_getTypeEncoding(m), (IMP)my_ctpm_select_data, NULL);
		}
		if ((m = class_getInstanceMethod(cls, sel_registerName("didSelectPlanItem:isEnable:completion:"))) != NULL) {
			hook_one(cls, "didSelectPlanItem:isEnable:completion:", method_getTypeEncoding(m), (IMP)my_ctpm_select_enable_comp, NULL);
		}
		if ((m = class_getInstanceMethod(cls, sel_registerName("didSelectPlanItem:enable:completion:"))) != NULL) {
			hook_one(cls, "didSelectPlanItem:enable:completion:", method_getTypeEncoding(m), (IMP)my_ctpm_select_enable_comp, NULL);
		}
		if ((m = class_getInstanceMethod(cls, sel_registerName("didSelectPlanForDefaultVoice:completion:"))) != NULL) {
			hook_one(cls, "didSelectPlanForDefaultVoice:completion:", method_getTypeEncoding(m), (IMP)my_ctpm_select_voice_comp, NULL);
		}
	}
	static BOOL done_voice_spec;
	if (!done_voice_spec && (cls = objc_getClass("PSUIDefaultVoiceLineSpecifier")) != Nil) {
		done_voice_spec = YES;
		Method m;
		if ((m = class_getInstanceMethod(cls, sel_registerName("defaultVoiceLine:"))) != NULL) {
			hook_one(cls, "defaultVoiceLine:", method_getTypeEncoding(m), (IMP)my_default_voice_line_get, NULL);
		}
		if ((m = class_getInstanceMethod(cls, sel_registerName("setDefaultVoiceLine:specifier:"))) != NULL) {
			hook_one(cls, "setDefaultVoiceLine:specifier:", method_getTypeEncoding(m), (IMP)my_default_voice_line_set, (IMP *)&orig_default_voice_line_set);
		}
	}
	static BOOL done_plan_group;
	if (!done_plan_group && (cls = objc_getClass("PSUICellularDataPlanListGroup")) != Nil) {
		done_plan_group = YES;
		Method m = class_getInstanceMethod(cls, sel_registerName("selectPlanWithSpecifier:"));
		if (m != NULL) {
			hook_one(cls, "selectPlanWithSpecifier:", method_getTypeEncoding(m), (IMP)my_plan_list_select, (IMP *)&orig_plan_list_select);
		}
	}
	static BOOL done_data_items;
	if (!done_data_items && (cls = objc_getClass("PSUICellularDataListItemsController")) != Nil) {
		done_data_items = YES;
		Method m = class_getInstanceMethod(cls, sel_registerName("tableView:didSelectRowAtIndexPath:"));
		if (m != NULL) {
			hook_one(cls, "tableView:didSelectRowAtIndexPath:", method_getTypeEncoding(m), (IMP)my_data_items_did_select, (IMP *)&orig_data_items_did_select);
		}
		if ((m = class_getInstanceMethod(cls, sel_registerName("specifiers"))) != NULL) {
			hook_one(cls, "specifiers", method_getTypeEncoding(m), (IMP)my_data_items_specifiers, (IMP *)&orig_data_items_specifiers);
		}
	}
	/* the Cellular Data switch and the root row: the kernel's session, not CommCenter's (absent: always NO) */
	if (!done_cache && (cls = objc_getClass("PSUICoreTelephonyDataCache")) != Nil) {
		done_cache = YES;
		hook_one(cls, "isCellularDataEnabled", "B16@0:8", (IMP)my_data_enabled_cache, (IMP *)&orig_data_enabled_cache);
	}
	/*
	 * (2.2, iOS 27) the pane's Cellular Data switch is PSUICellularDataSpecifier (SettingsCellularUI): its getter
	 * -_isCellularDataEnabled: answers the kernel's session; a flip (-_setCellularDataEnabled:specifier:) changed nothing --
	 * display-only as on 16.5 (mobile data was the phone's only internet while Wi-Fi was parked) -- and the switch shows
	 * again. (2026-12-15) a flip now turns mobile data on or off: my_spec_set.
	 */
	if (!done_spec && (cls = objc_getClass("PSUICellularDataSpecifier")) != Nil) {
		done_spec = YES;
		hook_one(cls, "_isCellularDataEnabled:", "@24@0:8@16", (IMP)my_spec_enabled, NULL);
		hook_one(cls, "_setCellularDataEnabled:specifier:", "v32@0:8@16@24", (IMP)my_spec_set, NULL);
	}
	if (!done_pref && (cls = objc_getClass("PSListController")) != Nil) {
		done_pref = YES;
		hook_one(cls, "setPreferenceValue:specifier:", "v32@0:8@16@24", (IMP)my_set_pref, (IMP *)&orig_set_pref);
		hook_one(cls, "readPreferenceValue:", "@24@0:8@16", (IMP)my_read_pref, (IMP *)&orig_read_pref);
		hook_one(objc_getClass("PSSpecifier"), "performSetterWithValue:", "v24@0:8@16", (IMP)my_perform_setter,
		    (IMP *)&orig_perform_setter);
		hook_one(objc_getClass("PSSpecifier"), "performGetter", "@16@0:8", (IMP)my_perform_getter, (IMP *)&orig_perform_getter);
	}
	if (!done_list && (cls = objc_getClass("PSUIPrefsListController")) != Nil) {
		done_list = YES;
		hook_one(cls, "isCellularDataEnabled", "B16@0:8", (IMP)my_data_enabled_list, (IMP *)&orig_data_enabled_list);
	}
	if (!done_ct) {
		Class cls = objc_getClass("CoreTelephonyClient");
		if (cls != Nil) {
			done_ct = YES;
			hook_ct(cls);
			hook_operator_name(cls);
		}
	}
	if (!done_caps) {
		Class cls = objc_getClass("PSCapabilityManager");
		if (cls != Nil) {
			done_caps = YES;
			hook_caps(cls);
		}
	}
	hook_about_caches();
	hook_about_page();
	hook_watches();
}

/*
 * 1.5 (2026-11-16, user: "there's no cellular toggle in Control Center"), in SpringBoard only: Control Center's Connectivity
 * module makes its Cellular Data button only if +[CCUIConnectivityCellularDataViewController isSupported] -- MobileGestalt's
 * "cellular-data", NO here. Answered YES, and the button shows the kernel's data session (setEnabled:, as -_updateState does
 * from CommCenter); a tap shows it again rather than switching anything (-_toggleState goes to CommCenter, which does not
 * run here, and mobile data is the phone's only internet while Wi-Fi is parked) -- display-only, as the Settings switch.
 * Nothing of the Settings stand-ins above is hooked in SpringBoard. (2026-12-15: a tap now turns mobile data on or off.)
 */
static void
cc_show_state(id self)
{
	((void (*)(id, SEL, BOOL))objc_msgSend)(self, sel_registerName("setEnabled:"), data_switch_on());
	if ([self respondsToSelector:sel_registerName("setInoperative:")]) {
		((void (*)(id, SEL, BOOL))objc_msgSend)(self, sel_registerName("setInoperative:"), NO);
	}
}

static void my_cc_update_state(id self, SEL _cmd) { cc_show_state(self); }
static BOOL
my_cc_toggle_state(id self, SEL _cmd)
{
	data_switch_set(!data_switch_on(), "Control Center's Cellular Data button");      /* (2026-12-15: no longer display-only) */
	cc_show_state(self);
	return data_switch_on();
}

static BOOL done_cc;

/*
 * 2.0 (2026-11-23, iOS 27): Control Center's cellular button is a module of its own, CCUICellularDataModuleViewController
 * (ControlCenterUI): +isSupported, -updateStateAnimated:, -buttonTapped:forEvent: and the control template's primary action.
 * Same deal as 1.5: supported, it shows the kernel's data session (selected = up), and a tap shows it again (display-only).
 * (2026-12-15) a tap now turns mobile data on or off (cc27_toggle, below: kern.hakios.cellular_mode).
 */
static NSString *
cc26_subtitle_for(BOOL up)
{
	if (up) {
		NSString *op = (kernel_data_sim() == 2 && sim2_present())
		    ? kernel_string_for("kern.hakios.cellular_sim2_operator", @"SIM 2")
		    : modem_operator();
		if (op != nil && op.length > 0) return op;
	}
	NSArray *langs = [NSLocale preferredLanguages];
	BOOL zh = langs.count > 0 && [[langs firstObject] hasPrefix:@"zh"];
	if (zh) return up ? @"打开" : @"关闭";
	return up ? @"On" : @"Off";
}

static void (*orig_cc26_set_selected)(id, SEL, BOOL);
static void (*orig_cc26_set_subtitle)(id, SEL, id);
static void (*orig_cc26_set_enabled)(id, SEL, BOOL);
static id (*orig_cc26_plan_name)(id, SEL);

static void
my_cc26_set_selected(id self, SEL _cmd, BOOL selected)
{
	BOOL up = data_switch_on();
	(void)selected;
	if (orig_cc26_set_selected != NULL) {
		orig_cc26_set_selected(self, _cmd, up);
	}
}

static BOOL
my_cc26_is_selected(id self, SEL _cmd)
{
	return data_switch_on();
}

static BOOL
my_cc26_multi_sub(id self, SEL _cmd)
{
	return sim2_present();
}

static BOOL
my_cc26_conn_cell_enabled(id self, SEL _cmd)
{
	return data_switch_on();
}

static void
my_cc26_set_enabled(id self, SEL _cmd, BOOL enabled)
{
	BOOL up = data_switch_on();
	(void)enabled;
	if (orig_cc26_set_enabled != NULL) {
		orig_cc26_set_enabled(self, _cmd, up);
	}
}

static id
my_cc26_subtitle_with_state(id self, SEL _cmd, BOOL state)
{
	(void)state;
	return cc26_subtitle_for(data_switch_on());
}

static id
my_cc26_plan_name(id self, SEL _cmd)
{
	NSString *op = modem_operator();
	if (op != nil && op.length > 0) return op;
	return orig_cc26_plan_name != NULL ? orig_cc26_plan_name(self, _cmd) : nil;
}

static void
my_cc26_set_subtitle(id self, SEL _cmd, id subtitle)
{
	NSString *ours = cc26_subtitle_for(data_switch_on());
	(void)subtitle;
	if (orig_cc26_set_subtitle != NULL) {
		orig_cc26_set_subtitle(self, _cmd, ours);
	}
}

static id
my_cc26_subtitle(id self, SEL _cmd)
{
	return cc26_subtitle_for(data_switch_on());
}

static id (*orig_cc27_glyph)(id, SEL, id);
static void (*orig_cc26_private_update)(id, SEL);

/*
 * iOS 26.6.2 (23G90) -[CCUICellularDataModuleViewController _updateState] disassembled (0x223e4e76c..0x223e4e854):
 * Original _updateState does a direct dyld-cache BL to _CTServerConnectionGetCellularDataSettings (bypassing
 * __DATA,__interpose), gets (0,0,0), and writes "Off"/"关闭" into setValueText:, setSelectedValueText:,
 * templateView.subtitle, and sets enabled=0 / selected=0 on all views!
 * Drive the exact iOS 26.6.2 UI update path directly from kern.hakios.cellular_mode.
 */
static id cc27_last_weak;
static void cc27_remember(id vc);
static void cc26_apply_state(id self);
static void statusbar_republish(void);

static NSArray *
cc26_build_sim_actions(id vc)
{
	if (!sim2_present()) {
		return @[];
	}
	Class actCls = objc_getClass("UIAction");
	if (actCls == Nil) {
		return @[];
	}
	(void)vc;
	int cur = kernel_data_sim();
	NSString *op1 = modem_operator();
	if (op1 == nil || op1.length == 0) op1 = @"SIM 1";
	NSString *op2 = kernel_string_for("kern.hakios.cellular_sim2_operator", @"SIM 2");
	if (op2 == nil || op2.length == 0) op2 = @"SIM 2";
	NSString *num1 = kernel_string_for("kern.hakios.cellular_sim1_number", @"Primary");
	NSString *num2 = kernel_string_for("kern.hakios.cellular_sim2_number", @"Secondary");
	NSString *title1 = [NSString stringWithFormat:@"1 · %@", op1];
	NSString *title2 = [NSString stringWithFormat:@"2 · %@", op2];

	id (^make_act)(int, NSString *, NSString *, NSString *) = ^(int sim, NSString *title, NSString *sub, NSString *ident) {
		void (^handler)(id) = ^(id action) {
			(void)action;
			if (!data_switch_on()) {
				data_switch_set(YES, "Control Center SIM menu: turn data on");
			}
			kernel_data_sim_set(sim, sim == 2 ? "Control Center SIM 2" : "Control Center SIM 1");
			id cur_vc = objc_loadWeak(&cc27_last_weak);
			if (cur_vc != nil) {
				cc26_apply_state(cur_vc);
				id tpl = [cur_vc respondsToSelector:sel_registerName("templateViewForExpandedConnectivityModule")]
				    ? ((id (*)(id, SEL))objc_msgSend)(cur_vc, sel_registerName("templateViewForExpandedConnectivityModule")) : nil;
				if (tpl != nil && [tpl respondsToSelector:sel_registerName("updateVisibleMenuIfNeeded")]) {
					((void (*)(id, SEL))objc_msgSend)(tpl, sel_registerName("updateVisibleMenuIfNeeded"));
				}
			}
			statusbar_republish();
		};
		id act = ((id (*)(id, SEL, id, id, id, id))objc_msgSend)(
		    actCls, sel_registerName("actionWithTitle:image:identifier:handler:"),
		    title, nil, ident, handler);
		if (act != nil) {
			if ([act respondsToSelector:sel_registerName("setState:")]) {
				((void (*)(id, SEL, long long))objc_msgSend)(act, sel_registerName("setState:"), (cur == sim) ? 1LL : 0LL);
			}
			if (sub.length > 0 && [act respondsToSelector:sel_registerName("setSubtitle:")]) {
				((void (*)(id, SEL, id))objc_msgSend)(act, sel_registerName("setSubtitle:"), sub);
			}
		}
		return act;
	};
	id a1 = make_act(1, title1, num1, @"hakios.sim.1");
	id a2 = make_act(2, title2, num2, @"hakios.sim.2");
	NSMutableArray *arr = [NSMutableArray arrayWithCapacity:2];
	if (a1 != nil) [arr addObject:a1];
	if (a2 != nil) [arr addObject:a2];
	return arr;
}

static void
my_cc26_update_menu_actions(id self, SEL _cmd)
{
	(void)_cmd;
	cc27_remember(self);
	NSArray *acts = cc26_build_sim_actions(self);
	if ([self respondsToSelector:sel_registerName("setContentMenuActions:")]) {
		((void (*)(id, SEL, id))objc_msgSend)(self, sel_registerName("setContentMenuActions:"), acts);
	}
}

static id
my_cc26_content_menu_actions(id self, SEL _cmd)
{
	(void)_cmd;
	cc27_remember(self);
	return cc26_build_sim_actions(self);
}

static id
my_cc26_context_menu(id self, SEL _cmd)
{
	(void)_cmd;
	cc27_remember(self);
	if (!sim2_present()) {
		return nil;
	}
	Class menuCls = objc_getClass("UIMenu");
	if (menuCls == Nil) {
		return nil;
	}
	NSArray *acts = cc26_build_sim_actions(self);
	if (acts.count == 0) {
		return nil;
	}
	NSArray *langs = [NSLocale preferredLanguages];
	BOOL zh = langs.count > 0 && [[langs firstObject] hasPrefix:@"zh"];
	NSString *title = zh ? @"蜂窝数据" : @"Cellular Data";
	return ((id (*)(id, SEL, id, id))objc_msgSend)(menuCls, sel_registerName("menuWithTitle:children:"), title, acts);
}

static void
my_cc26_should_present_menu(id self, SEL _cmd, id view, void (^completion)(BOOL))
{
	(void)_cmd;
	(void)view;
	cc27_remember(self);
	BOOL show = sim2_present();
	say("control center: contextMenuShouldPresent -> %d (data_sim=%d)", show ? 1 : 0, kernel_data_sim());
	if (completion != nil) {
		completion(show);
	}
}

static void
cc26_apply_state(id self)
{
	if (self == nil) {
		return;
	}
	BOOL up = data_switch_on();
	BOOL enabled = (kernel_mode() & MODE_AIRPLANE) == 0;
	NSString *sub = cc26_subtitle_for(up);
	BOOL expanded = [self respondsToSelector:sel_registerName("isExpanded")]
	    ? ((BOOL (*)(id, SEL))objc_msgSend)(self, sel_registerName("isExpanded")) : NO;
	id btn = [self respondsToSelector:sel_registerName("buttonViewForCollapsedConnectivityModule")]
	    ? ((id (*)(id, SEL))objc_msgSend)(self, sel_registerName("buttonViewForCollapsedConnectivityModule")) : nil;
	id tpl = [self respondsToSelector:sel_registerName("templateViewForExpandedConnectivityModule")]
	    ? ((id (*)(id, SEL))objc_msgSend)(self, sel_registerName("templateViewForExpandedConnectivityModule")) : nil;
	id glyph = [self respondsToSelector:sel_registerName("glyphViewForExpandedConnectivityModule")]
	    ? ((id (*)(id, SEL))objc_msgSend)(self, sel_registerName("glyphViewForExpandedConnectivityModule")) : nil;

	if (orig_cc26_set_enabled != NULL) {
		orig_cc26_set_enabled(self, sel_registerName("_setEnabled:"), up);
	}
	if ([self respondsToSelector:sel_registerName("setValueText:")]) {
		((void (*)(id, SEL, id))objc_msgSend)(self, sel_registerName("setValueText:"), sub);
	}
	if ([self respondsToSelector:sel_registerName("setSelectedValueText:")]) {
		((void (*)(id, SEL, id))objc_msgSend)(self, sel_registerName("setSelectedValueText:"), sub);
	}
	if (tpl != nil) {
		if ([tpl respondsToSelector:sel_registerName("setSubtitle:")]) {
			((void (*)(id, SEL, id))objc_msgSend)(tpl, sel_registerName("setSubtitle:"), sub);
		}
		if ([tpl respondsToSelector:sel_registerName("setEnabled:")]) {
			((void (*)(id, SEL, BOOL))objc_msgSend)(tpl, sel_registerName("setEnabled:"), enabled);
		}
		if ([tpl respondsToSelector:sel_registerName("setSelected:")]) {
			((void (*)(id, SEL, BOOL))objc_msgSend)(tpl, sel_registerName("setSelected:"), up);
		}
		if ([tpl respondsToSelector:sel_registerName("setShowsMenuAffordance:")]) {
			((void (*)(id, SEL, BOOL))objc_msgSend)(tpl, sel_registerName("setShowsMenuAffordance:"), sim2_present());
		}
	}
	if ([self respondsToSelector:sel_registerName("setContentMenuActions:")]) {
		((void (*)(id, SEL, id))objc_msgSend)(self, sel_registerName("setContentMenuActions:"), cc26_build_sim_actions(self));
	}
	if (glyph != nil) {
		if ([glyph respondsToSelector:sel_registerName("setEnabled:")]) {
			((void (*)(id, SEL, BOOL))objc_msgSend)(glyph, sel_registerName("setEnabled:"), enabled);
		}
		if ([glyph respondsToSelector:sel_registerName("setSelected:")]) {
			((void (*)(id, SEL, BOOL))objc_msgSend)(glyph, sel_registerName("setSelected:"), up);
		}
	}
	if (orig_cc26_set_selected != NULL) {
		orig_cc26_set_selected(self, sel_registerName("setSelected:"), up && !expanded);
	}
	if (btn != nil) {
		if ([btn respondsToSelector:sel_registerName("setEnabled:")]) {
			((void (*)(id, SEL, BOOL))objc_msgSend)(btn, sel_registerName("setEnabled:"), enabled);
		}
		if ([btn respondsToSelector:sel_registerName("setSelected:")]) {
			((void (*)(id, SEL, BOOL))objc_msgSend)(btn, sel_registerName("setSelected:"), up);
		}
	}
	if (orig_cc27_glyph != NULL && [self respondsToSelector:sel_registerName("_updateGlyphImagesWithSignalStrength:")]) {
		((void (*)(id, SEL, id))objc_msgSend)(self, sel_registerName("_updateGlyphImagesWithSignalStrength:"), nil);
	}
	static int said_cc26;
	if (said_cc26++ < 12) {
		say("control center (23G90): applied up=%d enabled=%d sub='%s' btn=%d tpl=%d glyph=%d",
		    up ? 1 : 0, enabled ? 1 : 0, sub ? sub.UTF8String : "(nil)",
		    btn != nil ? 1 : 0, tpl != nil ? 1 : 0, glyph != nil ? 1 : 0);
	}
}

static void
cc27_show_state(id self)
{
	if (orig_cc26_private_update != NULL) {
		cc26_apply_state(self);
		return;
	}
	BOOL up = data_switch_on();
	NSString *sub = cc26_subtitle_for(up);

	/* (2.1) never greyed: enabled (the grey was the module's own enabled state, from CommCenter), selected = data up */
	if ([self respondsToSelector:sel_registerName("setEnabled:")]) {
		((void (*)(id, SEL, BOOL))objc_msgSend)(self, sel_registerName("setEnabled:"), YES);
	}
	if ([self respondsToSelector:sel_registerName("setSelected:")]) {
		((void (*)(id, SEL, BOOL))objc_msgSend)(self, sel_registerName("setSelected:"), up);
	}
	if ([self respondsToSelector:sel_registerName("setSubtitle:")]) {
		((void (*)(id, SEL, id))objc_msgSend)(self, sel_registerName("setSubtitle:"), sub);
	}
}

/*
 * (2.3) the Connectivity platter does not draw the module's own button: it shows a CCUIRoundButton
 * (-buttonViewForCollapsedConnectivityModule) and, expanded, a CCUIControlTemplateView
 * (-templateViewForExpandedConnectivityModule), each a control with its own enabled / selected state, left at "unavailable"
 * while 2.2 replaced Apple's update. Now Apple's update runs (with _isEnabled answered YES), then both views are set too.
 */
static void
cc27_set_view(id view, BOOL up)
{
	if (view == nil) {
		return;
	}
	NSString *sub = cc26_subtitle_for(up);
	if ([view respondsToSelector:sel_registerName("setEnabled:")]) {
		((void (*)(id, SEL, BOOL))objc_msgSend)(view, sel_registerName("setEnabled:"), YES);
	}
	if ([view respondsToSelector:sel_registerName("setSelected:")]) {
		((void (*)(id, SEL, BOOL))objc_msgSend)(view, sel_registerName("setSelected:"), up);
	}
	if ([view respondsToSelector:sel_registerName("setSubtitle:")]) {
		((void (*)(id, SEL, id))objc_msgSend)(view, sel_registerName("setSubtitle:"), sub);
	}
	if ([view respondsToSelector:sel_registerName("setCustomSubtitle:")]) {
		((void (*)(id, SEL, id))objc_msgSend)(view, sel_registerName("setCustomSubtitle:"), sub);
	}
}

static void
cc27_show_all(id self)
{
	BOOL up = data_switch_on();
	static int said_views;
	static const char *const getters[] = {
		"buttonViewForCollapsedConnectivityModule",
		"templateViewForExpandedConnectivityModule",
		"glyphViewForExpandedConnectivityModule",
	};

	cc27_show_state(self);
	for (size_t gi = 0; gi < sizeof(getters) / sizeof(getters[0]); gi++) {
		const char *getter = getters[gi];
		id view = [self respondsToSelector:sel_registerName(getter)] ? ((id (*)(id, SEL))objc_msgSend)(self, sel_registerName(getter)) : nil;

		cc27_set_view(view, up);
		if (said_views++ < 6) {
			/* (2.5) and its glyph state: the grey may be a named state ("disabled"?), not enabled / selected */
			id glyph = view && [view respondsToSelector:sel_registerName("glyphState")] ?
			    ((id (*)(id, SEL))objc_msgSend)(view, sel_registerName("glyphState")) : nil;
			id own = [self respondsToSelector:sel_registerName("glyphState")] ?
			    ((id (*)(id, SEL))objc_msgSend)(self, sel_registerName("glyphState")) : nil;
			say("control center: %s = %s: enabled, selected %d; its glyph state %s, the module's %s", getter,
			    view ? object_getClassName(view) : "(none)", up, glyph ? [[glyph description] UTF8String] : "nil",
			    own ? [[own description] UTF8String] : "nil");
		}
	}
}

/* (2.4) the platter's views get our state the moment the module is handed them (the getters were nil at every update) */
static void (*orig_set_button_view)(id, SEL, id);
static void (*orig_set_template_view)(id, SEL, id);
static void (*orig_set_glyph_view)(id, SEL, id);
static void
my_set_button_view(id self, SEL _cmd, id view)
{
	orig_set_button_view(self, _cmd, view);
	cc27_set_view(view, data_switch_on());
	say("control center: the platter's round button handed over (%s): enabled, selected %d", view ? object_getClassName(view) : "nil",
	    data_switch_on());
}
static void
my_set_template_view(id self, SEL _cmd, id view)
{
	orig_set_template_view(self, _cmd, view);
	cc27_set_view(view, data_switch_on());
	if (view != nil && [view respondsToSelector:sel_registerName("setShowsMenuAffordance:")]) {
		((void (*)(id, SEL, BOOL))objc_msgSend)(view, sel_registerName("setShowsMenuAffordance:"), sim2_present());
	}
}
static void
my_set_glyph_view(id self, SEL _cmd, id view)
{
	orig_set_glyph_view(self, _cmd, view);
	cc27_set_view(view, data_switch_on());
}

static void (*orig_cc27_update)(id, SEL, BOOL);
static void (*orig_cc27_private_update)(id, SEL, BOOL);

/*
 * (2.6, 2026-11-24) WHY IT STAYED GREY: -[CCUICellularDataModuleViewController _applyStateWithCapable:enabled:airplaneMode:
 * animated:] (disassembled, 24A437) lights the button only for capable == 1 && enabled == 1 && airplaneMode == 0 and draws
 * "not capable" its own way; its values come from CoreTelephony on a serial queue (_updateStateAnimated:'s block), which
 * answers "not capable" without CommCenter -- after 2.1-2.5 had set the views. Now that method gets capable 1, enabled =
 * the kernel's data session, airplane 0, and is also called directly at every update (no wait for CoreTelephony).
 * (2026-12-15) airplane = airplane mode as the kernel was told it (kern.hakios.cellular_mode), no longer always 0.
 */
static unsigned char
cc27_airplane(void)
{
	return (kernel_mode() & MODE_AIRPLANE) ? 1 : 0;
}

static void (*orig_cc27_apply)(id, SEL, unsigned char, unsigned char, unsigned char, BOOL);
static void
my_cc27_apply(id self, SEL _cmd, unsigned char capable, unsigned char enabled, unsigned char airplane, BOOL animated)
{
	static int said_apply;
	unsigned char up = data_switch_on() ? 1 : 0, ours = cc27_airplane();

	if (said_apply++ < 6) {
		say("control center: state from iOS capable %d enabled %d airplane %d -> ours capable 1 enabled %d airplane %d",
		    capable, enabled, airplane, up, ours);
	}
	orig_cc27_apply(self, _cmd, 1, up, ours, animated);
}

/*
 * (2.7, 2026-11-24, user: "the symbol inside is greyed out ... showing like 0 bars") -_glyphImageForSignalStrength: makes the
 * SF Symbol "cellularbars" filled to the strength CoreTelephony reports -- none here, so 0 bars. Now the same symbol, with
 * Apple's configuration, filled to the kernel's bars (kern.hakios.cellular_bars, 0..4, as the status bar shows them).
 */
static int
kernel_bars(void)
{
	int v = 0;
	size_t n = sizeof(v);

	if (sysctlbyname("kern.hakios.cellular_bars", &v, &n, NULL, 0) != 0) {
		return 0;
	}
	return v < 0 ? 0 : v > 4 ? 4 : v;
}

static id (*orig_cc27_glyph)(id, SEL, id);
static id
my_cc27_glyph(id self, SEL _cmd, id strength)
{
	UIImage *apple = orig_cc27_glyph(self, _cmd, strength);
	SEL make = sel_registerName("systemImageNamed:variableValue:withConfiguration:");
	UIImage *mine = nil;
	static int said_glyph;

	if ([UIImage respondsToSelector:make]) {
		mine = ((id (*)(id, SEL, id, double, id))objc_msgSend)([UIImage class], make, @"cellularbars", kernel_bars() / 4.0,
		    [apple respondsToSelector:@selector(symbolConfiguration)] ? apple.symbolConfiguration : nil);
	}
	if (said_glyph++ < 4) {
		say("control center: glyph: %d bars (%s)", kernel_bars(), mine != nil ? "ours" : "Apple's: no symbol made");
	}
	return mine ?: apple;
}

static void
cc27_apply_now(id self, BOOL animated)
{
	SEL apply = sel_registerName("_applyStateWithCapable:enabled:airplaneMode:animated:");
	SEL glyphs = sel_registerName("_updateGlyphImagesWithSignalStrength:");

	if (orig_cc27_apply != NULL && [self respondsToSelector:apply]) {
		((void (*)(id, SEL, unsigned char, unsigned char, unsigned char, BOOL))objc_msgSend)(self, apply, 1,
		    data_switch_on() ? 1 : 0, cc27_airplane(), animated);
	}
	if (orig_cc27_glyph != NULL && [self respondsToSelector:glyphs]) {
		((void (*)(id, SEL, id))objc_msgSend)(self, glyphs, nil);      /* (our glyph above ignores the strength) */
	}
}


/*
 * (2026-12-15) a tap on the button turns mobile data on or off. Each way in (the module's toggle, the round button, the
 * expanded tile and its glyph) comes here; one tap may come by two of them, so a second within half a second is not a
 * second toggle.
 */
static void
cc27_toggle(id self, const char *how)
{
	static CFAbsoluteTime last;
	CFAbsoluteTime now = CFAbsoluteTimeGetCurrent();

	if (now - last >= 0.5) {
		last = now;
		data_switch_set(!data_switch_on(), how);
	}
	cc27_apply_now(self, YES);
	cc27_show_all(self);
}

/*
 * (2026-12-15, owner's test) a change made in Settings: Control Center's button showed the old state and the status bar kept
 * "LTE". SpringBoard keeps the last cellular module it drew (weakly) and, on com.ioshyper.cellular.mode, draws it again and
 * publishes the status bar's cellular entry again; the entry's network type is hidden (type 0) while mobile data is off,
 * as an iPhone shows it (bars and carrier stay: calls and texts go on).
 */
static id cc27_last_weak;
static void cc27_remember(id vc) { objc_storeWeak(&cc27_last_weak, vc); }

/* no SIM in any slot, or the modem crashed (drivers/board/mpss.c) */
static bool
no_service(void)
{
	int v = 0;
	size_t n = sizeof(v);

	return sysctlbyname("kern.hakios.cellular_no_service", &v, &n, NULL, 0) == 0 && v != 0;
}

typedef id (*cell_entry_fn)(Class, SEL, long long, id, id, id, BOOL, BOOL, BOOL, BOOL, BOOL, long long, BOOL, long long,
    long long, BOOL);
static cell_entry_fn orig_cell_entry;
static SEL cell_entry_sel;

static id
my_cell_entry(Class cls, SEL _cmd, long long type, id string, id crossfade, id badge, BOOL wifi_calling, BOOL forwarding,
    BOOL sos_disabled, BOOL sos, BOOL bootstrap, long long status, BOOL low_data, long long raw, long long display,
    BOOL display_raw)
{
	if (!data_switch_on()) {
		type = 0;       /* (no network type while mobile data is off) */
	}
	if (status == 3) {
		type = 0;       /* (2026-12-16, issue #7: searching, the bar said LTE -- there is no network to name) */
		if (no_service()) {
			status = 5;     /* without a SIM nothing is searched for: the bars stand still, empty */
			display = 0;
		}
	}
	return orig_cell_entry(cls, _cmd, type, string, crossfade, badge, wifi_calling, forwarding, sos_disabled, sos, bootstrap,
	    status, low_data, raw, display, display_raw);
}

static void
hook_cell_entry(void)
{
	Class cls = objc_getClass("STStatusBarDataCellularEntry");
	Method m;

	if (orig_cell_entry != NULL || cls == Nil) {
		return;
	}
	cell_entry_sel = sel_registerName("entryWithType:stringValue:crossfadeStringValue:badgeStringValue:wifiCalling:"
	    "callForwarding:showsSOSWhenDisabled:sosAvailable:isBootstrapCellular:status:lowDataMode:rawValue:displayValue:"
	    "displayRawValue:");
	if ((m = class_getClassMethod(cls, cell_entry_sel)) == NULL) {
		say("status bar: +[STStatusBarDataCellularEntry entryWithType:...] missing: the network type stays shown");
		return;
	}
	orig_cell_entry = (cell_entry_fn)method_setImplementation(m, (IMP)my_cell_entry);
	say("status bar: +[STStatusBarDataCellularEntry entryWithType:...] hooked (no network type while mobile data is off)");
}

/* the status bar's cellular entry published again now (as components/statusbar/sb_cellular.c does every 5 s on a change) */
static void
statusbar_republish(void)
{
	static id publisher;
	Class pub_cls = objc_getClass("STStatusBarOverridesStatusDomainPublisher");
	Class entry_cls = objc_getClass("STStatusBarDataCellularEntry");
	char op[128] = "";
	size_t n = sizeof(op) - 1;
	int registered = 0, bars = 0, radio = 0, dbm = 0, up = 0, sim2 = 0;
	size_t k = sizeof(int);

	if (pub_cls == Nil || entry_cls == Nil || orig_cell_entry == NULL) {
		return;
	}
	sysctlbyname("kern.hakios.cellular_up", &up, &k, NULL, 0);
	if (!up) {
		return;
	}
	k = sizeof(int); sysctlbyname("kern.hakios.cellular_registered", &registered, &k, NULL, 0);
	k = sizeof(int); sysctlbyname("kern.hakios.cellular_bars", &bars, &k, NULL, 0);
	k = sizeof(int); sysctlbyname("kern.hakios.cellular_radio", &radio, &k, NULL, 0);
	k = sizeof(int); sysctlbyname("kern.hakios.cellular_dbm", &dbm, &k, NULL, 0);
	k = sizeof(int); sysctlbyname("kern.hakios.cellular_sim2_present", &sim2, &k, NULL, 0);
	sysctlbyname("kern.hakios.cellular_operator", op, &n, NULL, 0);
	long long type = radio == 12 ? 10 : radio == 8 ? 6 : radio == 5 ? 4 : radio == 4 ? 3 : 6;
	bars = bars < 0 ? 0 : bars > 4 ? 4 : bars;
	if (publisher == nil) {
		publisher = [[pub_cls alloc] init];
		if (publisher == nil) {
			return;
		}
	}
	int dsim = kernel_data_sim();
	NSString *name = registered && op[0] != 0 ? [NSString stringWithUTF8String:op] : nil;
	NSString *name2 = sim2 ? kernel_string_for("kern.hakios.cellular_sim2_operator", name) : nil;
	NSString *badge1 = sim2 ? @"1" : nil;
	id entry = my_cell_entry(entry_cls, cell_entry_sel, (sim2 && dsim == 2) ? 0 : type, name, nil, badge1, NO, NO, NO, NO, NO, registered ? 5 : 3, NO,
	    (long long)dbm, (long long)bars, NO);
	id entry2 = sim2 ? my_cell_entry(entry_cls, cell_entry_sel, (dsim == 2) ? type : 0, name2, nil, @"2", NO, NO, NO, NO, NO, registered ? 5 : 3, NO,
	    (long long)dbm, (long long)bars, NO) : nil;
	if (entry == nil) {
		return;
	}
	[entry retain];
	if (entry2 != nil) [entry2 retain];
	id update = [[^(id data) {
		SEL set = sel_registerName("setEntry:forKey:");

		if (data != nil && [data respondsToSelector:set]) {
			((void (*)(id, SEL, id, id))objc_msgSend)(data, set, entry, @"cellularEntry");
			if (entry2 != nil) {
				((void (*)(id, SEL, id, id))objc_msgSend)(data, set, entry2, @"secondaryCellularEntry");
			}
		}
		[entry release];
		if (entry2 != nil) [entry2 release];
	} copy] autorelease];
	((void (*)(id, SEL, id))objc_msgSend)(publisher, sel_registerName("updateDataWithBlock:"), update);
	say("status bar: cellular entry published again (network type %s, sim2=%d)", data_switch_on() ? "shown" : "hidden", sim2 ? 1 : 0);
}

static void
cellular_mode_changed(void)
{
	id vc = objc_loadWeak(&cc27_last_weak);

	hook_cell_entry();
	if (vc != nil) {
		cc27_apply_now(vc, YES);
		cc27_show_all(vc);
	}
	statusbar_republish();
	data_off_keep();
}

static BOOL my_cc27_toggle(id self, SEL _cmd) { cc27_toggle(self, "Control Center: _toggleState"); return data_switch_on(); }
static void
my_cc27_update(id self, SEL _cmd, BOOL animated)
{
	cc27_remember(self);
	if (orig_cc27_update != NULL) {
		orig_cc27_update(self, _cmd, animated);
	}
	cc27_apply_now(self, animated);
	cc27_show_all(self);
}
static void
my_cc27_private_update(id self, SEL _cmd, BOOL animated)
{
	cc27_remember(self);
	if (orig_cc27_private_update != NULL) {
		orig_cc27_private_update(self, _cmd, animated);
	}
	cc27_apply_now(self, animated);
	cc27_show_all(self);
}
static void
cc26_reapply_soon(void)
{
	static const int64_t delays_ms[] = { 150, 600 };
	for (size_t i = 0; i < 2; i++) {
		dispatch_after(dispatch_time(DISPATCH_TIME_NOW, delays_ms[i] * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
			id vc = objc_loadWeak(&cc27_last_weak);
			if (vc != nil) {
				cc27_show_all(vc);
			}
		});
	}
}

static void (*orig_cc26_update)(id, SEL);
static void (*orig_cc26_private_update)(id, SEL);
static void
my_cc26_update(id self, SEL _cmd)
{
	(void)_cmd;
	cc27_remember(self);
	cc26_apply_state(self);
	cc26_reapply_soon();
}
static void
my_cc26_private_update(id self, SEL _cmd)
{
	(void)_cmd;
	cc27_remember(self);
	cc26_apply_state(self);
	cc26_reapply_soon();
}
static void (*orig_cc26_view_appearing)(id, SEL, BOOL);
static void
my_cc26_view_appearing(id self, SEL _cmd, BOOL animated)
{
	cc27_remember(self);
	if (orig_cc26_view_appearing != NULL) {
		orig_cc26_view_appearing(self, _cmd, animated);
	}
	cc27_apply_now(self, animated);
	cc27_show_all(self);
}
static void my_cc27_tapped(id self, SEL _cmd, id button, id event) { cc27_toggle(self, "Control Center: button tapped"); }
static void my_cc27_primary(id self, SEL _cmd, id view) { cc27_toggle(self, "Control Center: primary action"); }
static BOOL
my_cc26_primary_bool(id self, SEL _cmd, id view)
{
	(void)_cmd;
	(void)view;
	cc27_remember(self);
	if (sim2_present() && data_switch_on()) {
		say("control center: primary action deferred to dual-SIM context menu");
		return NO;
	}
	cc27_toggle(self, "Control Center: primary action (23G90)");
	return YES;
}
static void my_cc27_glyph_action(id self, SEL _cmd, id view) { cc27_toggle(self, "Control Center: glyph action"); }
static void my_cc27_round_tapped(id self, SEL _cmd) { cc27_toggle(self, "Control Center: round button tapped"); }

static BOOL done_conn_mod;
static void (*orig_set_wifi_only_sku)(id, SEL, BOOL);
static void
my_set_wifi_only_sku(id self, SEL _cmd, BOOL v)
{
	(void)v;
	if (orig_set_wifi_only_sku != NULL) {
		orig_set_wifi_only_sku(self, _cmd, NO);
	}
}

static BOOL done_cc_main_diag, done_sbcc_diag, done_ccs_meta, done_ccs_repo;
static id cc_main_vc_weak;

static id (*orig_ccs_req_caps)(id, SEL);
static id
my_ccs_req_caps(id self, SEL _cmd)
{
	id caps = orig_ccs_req_caps ? orig_ccs_req_caps(self, _cmd) : nil;
	if ([caps isKindOfClass:[NSSet class]] && [(NSSet *)caps containsObject:@"arm64e"]) {
		NSMutableSet *m = [caps mutableCopy];
		[m removeObject:@"arm64e"];
		return [m autorelease];
	}
	return caps;
}

static id (*orig_ccs_filter_gestalt)(id, SEL, id);
static id
my_ccs_filter_gestalt(id self, SEL _cmd, id metaSet)
{
	id out = orig_ccs_filter_gestalt ? orig_ccs_filter_gestalt(self, _cmd, metaSet) : nil;
	static int said_fg;
	if (said_fg++ < 6) {
		NSUInteger in_n = [metaSet respondsToSelector:@selector(count)] ? [metaSet count] : 0;
		NSUInteger out_n = [out respondsToSelector:@selector(count)] ? [out count] : 0;
		say("ccs-filter: _queue_filterModuleMetadataByGestalt in=%lu -> out=%lu",
		    (unsigned long)in_n, (unsigned long)out_n);
	}
	return out;
}

static void
dump_cc_dir(const char *tag)
{
	const char *dir = "/private/var/mobile/Library/ControlCenter";
	DIR *d = opendir(dir);
	if (d == NULL) {
		say("cc-diag[%s]: opendir %s failed (%d)", tag, dir, errno);
		return;
	}
	struct dirent *de;
	int count = 0;
	while ((de = readdir(d)) != NULL) {
		if (de->d_name[0] == '.' && (de->d_name[1] == '\0' || (de->d_name[1] == '.' && de->d_name[2] == '\0'))) {
			continue;
		}
		char path[320];
		struct stat st;
		snprintf(path, sizeof(path), "%s/%s", dir, de->d_name);
		long long sz = (stat(path, &st) == 0) ? (long long)st.st_size : -1;
		say("cc-diag[%s]: file %s (%lld B)", tag, de->d_name, sz);
		count++;
	}
	closedir(d);
	if (count == 0) {
		say("cc-diag[%s]: %s is EMPTY", tag, dir);
	}
	@autoreleasepool {
		NSDictionary *cis = [NSDictionary dictionaryWithContentsOfFile:@"/private/var/mobile/Library/ControlCenter/ControlsIconState.plist"];
		if ([cis isKindOfClass:[NSDictionary class]]) {
			id iconLists = [cis objectForKey:@"iconLists"];
			NSUInteger nlists = [iconLists isKindOfClass:[NSArray class]] ? [(NSArray *)iconLists count] : 0;
			say("cc-diag[%s]: ControlsIconState keys=%s iconLists=%lu",
			    tag, [[cis allKeys] componentsJoinedByString:@","].UTF8String, (unsigned long)nlists);
			if ([iconLists isKindOfClass:[NSArray class]]) {
				for (NSUInteger i = 0; i < nlists && i < 6; i++) {
					id lst = [(NSArray *)iconLists objectAtIndex:i];
					NSUInteger cnt = [lst isKindOfClass:[NSArray class]] ? [(NSArray *)lst count] : 0;
					say("cc-diag[%s]:   list[%lu] count=%lu", tag, (unsigned long)i, (unsigned long)cnt);
				}
			}
		} else {
			say("cc-diag[%s]: ControlsIconState.plist missing or not dict", tag);
		}
	}
}

static void
dump_view_tree(const char *tag, UIView *v, int depth, int max_depth)
{
	if (v == nil || ![v isKindOfClass:[UIView class]]) {
		return;
	}
	CGRect f = v.frame;
	float lo = v.layer ? v.layer.opacity : -1.0f;
	NSUInteger nsub = v.subviews.count;
	say("cc-diag[%s]: %*s%s f=(%.0f,%.0f %.0fx%.0f) a=%.2f lo=%.2f hid=%d sub=%lu",
	    tag, depth * 2, "", object_getClassName(v),
	    f.origin.x, f.origin.y, f.size.width, f.size.height,
	    (double)v.alpha, (double)lo, v.hidden ? 1 : 0, (unsigned long)nsub);
	if (depth >= max_depth) {
		return;
	}
	for (NSUInteger i = 0; i < nsub && i < 12; i++) {
		dump_view_tree(tag, [v.subviews objectAtIndex:i], depth + 1, max_depth);
	}
}

static void
dump_cc_main_vc(id mainVC, const char *tag)
{
	if (mainVC == nil) {
		say("cc-diag[%s]: mainVC is nil", tag);
		return;
	}
	@autoreleasepool {
		unsigned long long pstate = [mainVC respondsToSelector:sel_registerName("presentationState")]
		    ? ((unsigned long long (*)(id, SEL))objc_msgSend)(mainVC, sel_registerName("presentationState")) : 999;
		unsigned long long tstate = [mainVC respondsToSelector:sel_registerName("transitionState")]
		    ? ((unsigned long long (*)(id, SEL))objc_msgSend)(mainVC, sel_registerName("transitionState")) : 999;
		unsigned long long pages = [mainVC respondsToSelector:sel_registerName("overlayPageCount")]
		    ? ((unsigned long long (*)(id, SEL))objc_msgSend)(mainVC, sel_registerName("overlayPageCount")) : 999;
		unsigned long long rows = [mainVC respondsToSelector:sel_registerName("moduleRowCount")]
		    ? ((unsigned long long (*)(id, SEL))objc_msgSend)(mainVC, sel_registerName("moduleRowCount")) : 999;
		BOOL active = [mainVC respondsToSelector:sel_registerName("isActive")]
		    ? ((BOOL (*)(id, SEL))objc_msgSend)(mainVC, sel_registerName("isActive")) : NO;
		BOOL showingRoot = [mainVC respondsToSelector:sel_registerName("isShowingRootView")]
		    ? ((BOOL (*)(id, SEL))objc_msgSend)(mainVC, sel_registerName("isShowingRootView")) : NO;
		say("cc-diag[%s]: %s pstate=%llu tstate=%llu pages=%llu rows=%llu active=%d root=%d",
		    tag, object_getClassName(mainVC), pstate, tstate, pages, rows, active ? 1 : 0, showingRoot ? 1 : 0);

		UIView *v = [mainVC respondsToSelector:@selector(viewIfLoaded)] ? [mainVC viewIfLoaded] : nil;
		UIWindow *win = v ? v.window : nil;
		if (win != nil) {
			CGRect wf = win.frame;
			say("cc-diag[%s]: window=%s f=(%.0f,%.0f %.0fx%.0f) a=%.2f hid=%d lvl=%.1f",
			    tag, object_getClassName(win), wf.origin.x, wf.origin.y, wf.size.width, wf.size.height,
			    (double)win.alpha, win.hidden ? 1 : 0, (double)win.windowLevel);
		} else {
			say("cc-diag[%s]: view=%p window=nil", tag, v);
		}
		if (v != nil) {
			dump_view_tree(tag, v, 0, 2);
		}
		id pVC = [mainVC respondsToSelector:sel_registerName("pagingViewController")]
		    ? ((id (*)(id, SEL))objc_msgSend)(mainVC, sel_registerName("pagingViewController")) : nil;
		if (pVC != nil) {
			long long pc = [pVC respondsToSelector:sel_registerName("pageCount")]
			    ? ((long long (*)(id, SEL))objc_msgSend)(pVC, sel_registerName("pageCount")) : -1;
			long long mr = [pVC respondsToSelector:sel_registerName("moduleRowCount")]
			    ? ((long long (*)(id, SEL))objc_msgSend)(pVC, sel_registerName("moduleRowCount")) : -1;
			id im = [pVC respondsToSelector:sel_registerName("iconModel")]
			    ? ((id (*)(id, SEL))objc_msgSend)(pVC, sel_registerName("iconModel")) : nil;
			id rf = (im && [im respondsToSelector:sel_registerName("rootFolder")])
			    ? ((id (*)(id, SEL))objc_msgSend)(im, sel_registerName("rootFolder")) : nil;
			NSArray *lists = (rf && [rf respondsToSelector:sel_registerName("lists")])
			    ? ((id (*)(id, SEL))objc_msgSend)(rf, sel_registerName("lists")) : nil;
			id sv = [pVC respondsToSelector:sel_registerName("scrollView")]
			    ? ((id (*)(id, SEL))objc_msgSend)(pVC, sel_registerName("scrollView")) : nil;
			CGSize csz = [sv isKindOfClass:[UIScrollView class]] ? ((UIScrollView *)sv).contentSize : (CGSize){0, 0};
			CGPoint cof = [sv isKindOfClass:[UIScrollView class]] ? ((UIScrollView *)sv).contentOffset : (CGPoint){0, 0};
			say("cc-diag[%s]: pagingVC pc=%ld mr=%ld lists=%lu sv.csz=(%.0f,%.0f) sv.off=(%.0f,%.0f)",
			    tag, pc, mr, (unsigned long)(lists ? lists.count : 0),
			    csz.width, csz.height, cof.x, cof.y);
			if ([lists isKindOfClass:[NSArray class]]) {
				for (NSUInteger i = 0; i < lists.count && i < 6; i++) {
					id l = [lists objectAtIndex:i];
					NSArray *icons = [l respondsToSelector:sel_registerName("icons")]
					    ? ((id (*)(id, SEL))objc_msgSend)(l, sel_registerName("icons")) : nil;
					say("cc-diag[%s]:   folder.list[%lu] icons=%lu", tag, (unsigned long)i, (unsigned long)(icons ? icons.count : 0));
				}
			}
			id curList = [pVC respondsToSelector:sel_registerName("currentIconlistView")]
			    ? ((id (*)(id, SEL))objc_msgSend)(pVC, sel_registerName("currentIconlistView")) : nil;
			if ([curList isKindOfClass:[UIView class]]) {
				dump_view_tree(tag, (UIView *)curList, 0, 1);
			}
		}
		id mim = [mainVC respondsToSelector:sel_registerName("moduleInstanceManager")]
		    ? ((id (*)(id, SEL))objc_msgSend)(mainVC, sel_registerName("moduleInstanceManager")) : nil;
		if (mim != nil) {
			NSArray *insts = [mim respondsToSelector:sel_registerName("moduleInstances")]
			    ? ((id (*)(id, SEL))objc_msgSend)(mim, sel_registerName("moduleInstances")) : nil;
			NSSet *loadable = [mim respondsToSelector:sel_registerName("loadableModuleIdentifiers")]
			    ? ((id (*)(id, SEL))objc_msgSend)(mim, sel_registerName("loadableModuleIdentifiers")) : nil;
			say("cc-diag[%s]: moduleInstanceManager instances=%lu loadable=%lu",
			    tag, (unsigned long)(insts ? insts.count : 0), (unsigned long)(loadable ? loadable.count : 0));
		}
		static BOOL tried_reset;
		if (!tried_reset && pages == 0 && [mainVC respondsToSelector:sel_registerName("resetToDefaultLayoutWithCompletionHandler:")]) {
			tried_reset = YES;
			say("cc-diag[%s]: pages==0 -> invoking resetToDefaultLayoutWithCompletionHandler:", tag);
			void (^cb)(BOOL, NSError *) = ^(BOOL ok, NSError *err) {
				say("cc-diag[reset]: done ok=%d err=%s", ok ? 1 : 0, err ? err.description.UTF8String : "nil");
			};
			((void (*)(id, SEL, id))objc_msgSend)(mainVC, sel_registerName("resetToDefaultLayoutWithCompletionHandler:"), cb);
		}
	}
}

static void (*orig_cc_set_pstate)(id, SEL, unsigned long long);
static void
my_cc_set_pstate(id self, SEL _cmd, unsigned long long state)
{
	objc_storeWeak(&cc_main_vc_weak, self);
	if (orig_cc_set_pstate != NULL) {
		orig_cc_set_pstate(self, _cmd, state);
	}
}

static void (*orig_sbcc_will_present)(id, SEL);
static void
my_sbcc_will_present(id self, SEL _cmd)
{
	if (orig_sbcc_will_present != NULL) {
		orig_sbcc_will_present(self, _cmd);
	}
}

static void
try_cc_diag_hooks(void)
{
	if (!done_cc_main_diag) {
		Class mcls = objc_getClass("CCUIMainViewController");
		if (mcls != Nil) {
			done_cc_main_diag = YES;
			Method m = class_getInstanceMethod(mcls, sel_registerName("setPresentationState:"));
			const char *t = m ? method_getTypeEncoding(m) : NULL;
			if (t != NULL) {
				hook_one(mcls, "setPresentationState:", t, (IMP)my_cc_set_pstate, (IMP *)&orig_cc_set_pstate);
			}
		}
	}
	if (!done_sbcc_diag) {
		Class sbcls = objc_getClass("SBControlCenterController");
		if (sbcls != Nil) {
			done_sbcc_diag = YES;
			Method m = class_getInstanceMethod(sbcls, sel_registerName("_willPresent"));
			const char *t = m ? method_getTypeEncoding(m) : NULL;
			if (t != NULL) {
				hook_one(sbcls, "_willPresent", t, (IMP)my_sbcc_will_present, (IMP *)&orig_sbcc_will_present);
			}
		}
	}
	if (!done_ccs_meta) {
		Class ccls = objc_getClass("CCSModuleMetadata");
		if (ccls != Nil) {
			done_ccs_meta = YES;
			Method m = class_getInstanceMethod(ccls, sel_registerName("requiredDeviceCapabilities"));
			const char *t = m ? method_getTypeEncoding(m) : NULL;
			if (t != NULL) {
				hook_one(ccls, "requiredDeviceCapabilities", t, (IMP)my_ccs_req_caps, (IMP *)&orig_ccs_req_caps);
			}
		}
	}
	if (!done_ccs_repo) {
		Class rcls = objc_getClass("CCSModuleRepository");
		if (rcls != Nil) {
			done_ccs_repo = YES;
			Method m = class_getInstanceMethod(rcls, sel_registerName("_queue_filterModuleMetadataByGestalt:"));
			const char *t = m ? method_getTypeEncoding(m) : NULL;
			if (t != NULL) {
				hook_one(rcls, "_queue_filterModuleMetadataByGestalt:", t, (IMP)my_ccs_filter_gestalt, (IMP *)&orig_ccs_filter_gestalt);
			}
		}
	}
}

static void
try_cc_hooks(void)
{
	Class cls;

	try_cc_diag_hooks();

	if (!done_conn_mod && (cls = objc_getClass("CCUIConnectivityModuleViewController")) != Nil) {
		done_conn_mod = YES;
		hook_one(cls, "isWifiOnlySKU", "B16@0:8", (IMP)ret_no, NULL);
		hook_one(cls, "setWifiOnlySKU:", "v20@0:8B16", (IMP)my_set_wifi_only_sku, (IMP *)&orig_set_wifi_only_sku);
	}
	static BOOL done_conn_mgr;
	if (!done_conn_mgr && (cls = objc_getClass("CCUIConnectivityManager")) != Nil) {
		done_conn_mgr = YES;
		list_once("CCUIConnectivityManager");
		if (class_getInstanceMethod(cls, sel_registerName("isCellularDataEnabled")) != NULL) {
			hook_one(cls, "isCellularDataEnabled", "B16@0:8", (IMP)my_cc26_conn_cell_enabled, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("cellularDataEnabled")) != NULL) {
			hook_one(cls, "cellularDataEnabled", "B16@0:8", (IMP)my_cc26_conn_cell_enabled, NULL);
		}
	}
	if (done_cc) {
		return;
	}
	if ((cls = objc_getClass("CCUICellularDataModuleViewController")) != Nil) {         /* iOS 26 (23G90) & iOS 27 (24A437) */
		done_cc = YES;
		list_once("CCUICellularDataModuleViewController");
		list_once("CCUIControlTemplateView");
		hook_one(object_getClass(cls), "isSupported", "B16@0:8", (IMP)ret_yes, NULL);
		if (class_getInstanceMethod(cls, sel_registerName("viewIsAppearing:")) != NULL) {
			hook_one(cls, "viewIsAppearing:", "v20@0:8B16", (IMP)my_cc26_view_appearing, (IMP *)&orig_cc26_view_appearing);
		}
		if (class_getInstanceMethod(cls, sel_registerName("setSelected:")) != NULL) {
			hook_one(cls, "setSelected:", "v20@0:8B16", (IMP)my_cc26_set_selected, (IMP *)&orig_cc26_set_selected);
		}
		if (class_getInstanceMethod(cls, sel_registerName("isSelected")) != NULL) {
			hook_one(cls, "isSelected", "B16@0:8", (IMP)my_cc26_is_selected, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("setSubtitle:")) != NULL) {
			hook_one(cls, "setSubtitle:", "v24@0:8@16", (IMP)my_cc26_set_subtitle, (IMP *)&orig_cc26_set_subtitle);
		}
		if (class_getInstanceMethod(cls, sel_registerName("subtitle")) != NULL) {
			hook_one(cls, "subtitle", "@16@0:8", (IMP)my_cc26_subtitle, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("_subtitleTextWithState:")) != NULL) {
			hook_one(cls, "_subtitleTextWithState:", "@20@0:8B16", (IMP)my_cc26_subtitle_with_state, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("_setEnabled:")) != NULL) {
			hook_one(cls, "_setEnabled:", "v20@0:8B16", (IMP)my_cc26_set_enabled, (IMP *)&orig_cc26_set_enabled);
		}
		if (class_getInstanceMethod(cls, sel_registerName("_currentCellularPlanName")) != NULL) {
			hook_one(cls, "_currentCellularPlanName", "@16@0:8", (IMP)my_cc26_plan_name, (IMP *)&orig_cc26_plan_name);
		}
		if (class_getInstanceMethod(cls, sel_registerName("_multipleSubscriptionsAvailable")) != NULL) {
			hook_one(cls, "_multipleSubscriptionsAvailable", "B16@0:8", (IMP)my_cc26_multi_sub, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("providesTemplateViewContextMenuDelegateForExpandedConnectivityModule")) != NULL) {
			hook_one(cls, "providesTemplateViewContextMenuDelegateForExpandedConnectivityModule", "B16@0:8", (IMP)ret_yes, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("_updateContentMenuActions")) != NULL) {
			hook_one(cls, "_updateContentMenuActions", "v16@0:8", (IMP)my_cc26_update_menu_actions, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("contentMenuActions")) != NULL) {
			hook_one(cls, "contentMenuActions", "@16@0:8", (IMP)my_cc26_content_menu_actions, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("contextMenuItems")) != NULL) {
			hook_one(cls, "contextMenuItems", "@16@0:8", (IMP)my_cc26_content_menu_actions, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("contextMenu")) != NULL) {
			hook_one(cls, "contextMenu", "@16@0:8", (IMP)my_cc26_context_menu, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("contextMenuShouldPresentForControlTemplateView:withCompletion:")) != NULL) {
			hook_one(cls, "contextMenuShouldPresentForControlTemplateView:withCompletion:", "v32@0:8@16@?24", (IMP)my_cc26_should_present_menu, NULL);
		}
		/* iOS 26.6.2 (23G90) uses updateState / _updateState (no Animated:); iOS 27 uses updateStateAnimated: */
		if (class_getInstanceMethod(cls, sel_registerName("updateState")) != NULL) {
			hook_one(cls, "updateState", "v16@0:8", (IMP)my_cc26_update, (IMP *)&orig_cc26_update);
		} else {
			hook_one(cls, "updateStateAnimated:", "v20@0:8B16", (IMP)my_cc27_update, (IMP *)&orig_cc27_update);
		}
		if (class_getInstanceMethod(cls, sel_registerName("_updateState")) != NULL) {
			hook_one(cls, "_updateState", "v16@0:8", (IMP)my_cc26_private_update, (IMP *)&orig_cc26_private_update);
		} else {
			hook_one(cls, "_updateStateAnimated:", "v20@0:8B16", (IMP)my_cc27_private_update, (IMP *)&orig_cc27_private_update);
		}
		hook_one(cls, "_isEnabled", "B16@0:8", (IMP)ret_yes, NULL);
		if (class_getInstanceMethod(cls, sel_registerName("_applyStateWithCapable:enabled:airplaneMode:animated:")) != NULL) {
			hook_one(cls, "_applyStateWithCapable:enabled:airplaneMode:animated:", "v32@0:8C16C20C24B28", (IMP)my_cc27_apply,
			    (IMP *)&orig_cc27_apply);
		}
		hook_one(cls, "_glyphImageForSignalStrength:", "@24@0:8@16", (IMP)my_cc27_glyph, (IMP *)&orig_cc27_glyph);
		hook_one(cls, "setButtonViewForCollapsedConnectivityModule:", "v24@0:8@16", (IMP)my_set_button_view,
		    (IMP *)&orig_set_button_view);
		hook_one(cls, "setTemplateViewForExpandedConnectivityModule:", "v24@0:8@16", (IMP)my_set_template_view,
		    (IMP *)&orig_set_template_view);
		if (class_getInstanceMethod(cls, sel_registerName("setGlyphViewForExpandedConnectivityModule:")) != NULL) {
			hook_one(cls, "setGlyphViewForExpandedConnectivityModule:", "v24@0:8@16", (IMP)my_set_glyph_view,
			    (IMP *)&orig_set_glyph_view);
		}
		hook_one(cls, "_isCellularDataRestricted", "B16@0:8", (IMP)ret_no, NULL);
		hook_one(cls, "_toggleState", "B16@0:8", (IMP)my_cc27_toggle, NULL);
		hook_one(cls, "buttonTapped:forEvent:", "v32@0:8@16@24", (IMP)my_cc27_tapped, NULL);
		Method pm = class_getInstanceMethod(cls, sel_registerName("performPrimaryActionForControlTemplateView:"));
		const char *pt = pm ? method_getTypeEncoding(pm) : NULL;
		if (pt != NULL && (pt[0] == 'B' || pt[0] == 'c')) {
			hook_one(cls, "performPrimaryActionForControlTemplateView:", pt, (IMP)my_cc26_primary_bool, NULL);
		} else {
			hook_one(cls, "performPrimaryActionForControlTemplateView:", "v24@0:8@16", (IMP)my_cc27_primary, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("performGlyphButtonActionForControlTemplateView:")) != NULL) {
			hook_one(cls, "performGlyphButtonActionForControlTemplateView:", "v24@0:8@16", (IMP)my_cc27_glyph_action, NULL);
		}
		if (class_getInstanceMethod(cls, sel_registerName("_glyphViewForExpandedConnectivityModuleTapped")) != NULL) {
			hook_one(cls, "_glyphViewForExpandedConnectivityModuleTapped", "v16@0:8", (IMP)my_cc27_round_tapped, NULL);
		}
		hook_one(cls, "_buttonViewForCollapsedConnectivityModuleTapped", "v16@0:8", (IMP)my_cc27_round_tapped, NULL);
		return;
	}
	if ((cls = objc_getClass("CCUIConnectivityCellularDataViewController")) == Nil) {     /* iOS 16 */
		return;
	}
	done_cc = YES;
	hook_one(object_getClass(cls), "isSupported", "B16@0:8", (IMP)ret_yes, NULL);
	hook_one(cls, "_updateState", "v16@0:8", (IMP)my_cc_update_state, NULL);
	hook_one(cls, "_toggleState", "B16@0:8", (IMP)my_cc_toggle_state, NULL);
}

/*
 * (2026-12-15) Airplane mode to the modem (kern.hakios.cellular_mode bit 1). Settings' and Control Center's airplane switches
 * set it through -[RadiosPreferences setAirplaneMode:] (AppSupport): hooked in both processes, the kernel told after iOS has
 * kept it. In SpringBoard also -[SBAirplaneModeController airplaneModeChanged] (RadiosPreferences' delegate: any change, by
 * any process -- Siri, Shortcuts), and once at its start: iOS's own setting read anew and the kernel told, so a restart
 * with airplane mode on comes up in airplane mode.
 */
static int
ios_airplane(void)
{
	Class cls = objc_getClass("RadiosPreferences");
	SEL get = sel_registerName("airplaneMode");
	id prefs;
	BOOL on;

	if (cls == Nil || ![cls instancesRespondToSelector:get]) {
		return -1;
	}
	prefs = [[cls alloc] init];
	if (prefs == nil) {
		return -1;
	}
	on = ((BOOL (*)(id, SEL))objc_msgSend)(prefs, get);
	[prefs release];
	return on ? 1 : 0;
}

static void
airplane_follow_ios(const char *why)
{
	int on = ios_airplane();

	if (on < 0) {
		say("%s: RadiosPreferences not there: airplane mode not read", why);
		return;
	}
	kernel_mode_set(MODE_AIRPLANE, on == 1, why);
}

static void (*orig_set_airplane)(id, SEL, BOOL);
static void
my_set_airplane(id self, SEL _cmd, BOOL on)
{
	orig_set_airplane(self, _cmd, on);
	kernel_mode_set(MODE_AIRPLANE, on, on ? "airplane mode on (setAirplaneMode:)" : "airplane mode off (setAirplaneMode:)");
}

static void (*orig_set_airplane_nm)(id, SEL, BOOL);
static void
my_set_airplane_nm(id self, SEL _cmd, BOOL on)
{
	orig_set_airplane_nm(self, _cmd, on);
	kernel_mode_set(MODE_AIRPLANE, on, on ? "airplane mode on (setAirplaneModeWithoutMirroring:)" :
	    "airplane mode off (setAirplaneModeWithoutMirroring:)");
}

static void (*orig_sb_airplane_changed)(id, SEL);
static void
my_sb_airplane_changed(id self, SEL _cmd)
{
	orig_sb_airplane_changed(self, _cmd);
	dispatch_async(dispatch_get_main_queue(), ^{
		@autoreleasepool {
			airplane_follow_ios("airplane mode changed (SpringBoard)");
		}
	});
}

/* a BOOL setter hooked whether the runtime spells its BOOL B or c */
static void
hook_bool_setter(Class cls, const char *name, IMP mine, IMP *orig)
{
	Method m = class_getInstanceMethod(cls, sel_registerName(name));
	const char *types = m ? method_getTypeEncoding(m) : NULL;

	hook_one(cls, name, types != NULL && strcmp(types, "v20@0:8c16") == 0 ? "v20@0:8c16" : "v20@0:8B16", mine, orig);
}

static void
try_airplane_hooks(void)
{
	static BOOL done_radios, done_sb;
	Class cls;

	if (!done_radios && (cls = objc_getClass("RadiosPreferences")) != Nil) {
		done_radios = YES;
		hook_bool_setter(cls, "setAirplaneMode:", (IMP)my_set_airplane, (IMP *)&orig_set_airplane);
		hook_bool_setter(cls, "setAirplaneModeWithoutMirroring:", (IMP)my_set_airplane_nm, (IMP *)&orig_set_airplane_nm);
	}
	if (!done_sb && strcmp(getprogname(), "SpringBoard") == 0 && (cls = objc_getClass("SBAirplaneModeController")) != Nil) {
		done_sb = YES;
		hook_one(cls, "airplaneModeChanged", "v16@0:8", (IMP)my_sb_airplane_changed, (IMP *)&orig_sb_airplane_changed);
	}
}

static BOOL in_springboard;

static BOOL done_safari_fm;
static void (*orig_safari_get_container)(id, SEL, id *, BOOL *);
static void
my_safari_get_container(id self, SEL _cmd, id *outURL, BOOL *outContainerized)
{
	(void)self;
	(void)_cmd;
	static int said_sf;
	NSURL *u = nil;
	Class recCls = objc_getClass("LSApplicationRecord");
	if (recCls != Nil) {
		SEL initSel = sel_registerName("initWithBundleIdentifier:allowPlaceholder:error:");
		if ([recCls instancesRespondToSelector:initSel]) {
			NSError *err = nil;
			id rec = ((id (*)(id, SEL, id, BOOL, id *))objc_msgSend)([recCls alloc], initSel, @"com.apple.mobilesafari", NO, &err);
			if (rec != nil) {
				if ([rec respondsToSelector:sel_registerName("dataContainerURL")]) {
					u = ((id (*)(id, SEL))objc_msgSend)(rec, sel_registerName("dataContainerURL"));
				}
				[rec release];
			}
		}
	}
	if (u == nil) {
		u = [NSURL fileURLWithPath:@"/private/var/mobile" isDirectory:YES];
	}
	if (outURL != NULL) {
		*outURL = u;
	}
	if (outContainerized != NULL) {
		*outContainerized = NO;
	}
	if (said_sf++ < 3) {
		say("SafariCore container fallback -> %s", u.path ? u.path.UTF8String : "(nil)");
	}
}

static void
try_safari_container_hook(void)
{
	if (done_safari_fm || in_springboard) {
		return;
	}
	Class fm = objc_getClass("NSFileManager");
	if (fm == Nil) {
		return;
	}
	SEL s = sel_registerName("_safari_getMobileSafariContainerDirectoryURL:isContainerized:");
	Method m = class_getInstanceMethod(fm, s);
	if (m == NULL) {
		return;
	}
	done_safari_fm = YES;
	const char *t = method_getTypeEncoding(m);
	hook_one(fm, "_safari_getMobileSafariContainerDirectoryURL:isContainerized:", t ? t : "v32@0:8^@16^B24",
	    (IMP)my_safari_get_container, (IMP *)&orig_safari_get_container);
}

static BOOL done_wifi_nav_ap, done_wifi_nav_wf, done_wifi_nav_sk;
static void (*orig_ap_vwa)(id, SEL, BOOL);
static void (*orig_wf_vwa)(id, SEL, BOOL);
static void (*orig_sk_vwa)(id, SEL, BOOL);

static void
wifi_nav_audit(id self, const char *tag)
{
	static int logged;
	UIViewController *vc = (UIViewController *)self;
	UINavigationController *nc = vc.navigationController;
	UINavigationItem *ni = vc.navigationItem;
	UINavigationBar *nb = nc ? nc.navigationBar : nil;
	NSUInteger stackCount = nc ? nc.viewControllers.count : 0;
	BOOL fixed = NO;

	if (nc != nil && stackCount > 1) {
		if (nc.navigationBarHidden) {
			[nc setNavigationBarHidden:NO animated:NO];
			fixed = YES;
		}
		if (ni != nil && ni.hidesBackButton) {
			[ni setHidesBackButton:NO animated:NO];
			fixed = YES;
		}
	}
	if (logged++ < 6 || fixed) {
		CGRect nbf = nb ? nb.frame : (CGRect){ { 0, 0 }, { 0, 0 } };
		UIEdgeInsets sa = vc.view ? vc.view.safeAreaInsets : (UIEdgeInsets){ 0, 0, 0, 0 };
		say("wifi-nav[%s]: nc=%s stack=%lu nbHid=%d nbFrame=(%.0f,%.0f %.0fx%.0f) hidesBack=%d left=%s saTop=%.0f fixed=%d",
		    tag, nc ? object_getClassName(nc) : "nil", (unsigned long)stackCount,
		    nc ? (int)nc.navigationBarHidden : -1, nbf.origin.x, nbf.origin.y, nbf.size.width, nbf.size.height,
		    ni ? (int)ni.hidesBackButton : -1,
		    (ni && ni.leftBarButtonItem) ? object_getClassName(ni.leftBarButtonItem) : "nil",
		    sa.top, fixed ? 1 : 0);
	}
}

static void my_ap_vwa(id self, SEL _cmd, BOOL animated) { if (orig_ap_vwa) orig_ap_vwa(self, _cmd, animated); wifi_nav_audit(self, "APNetworks"); }
static void my_wf_vwa(id self, SEL _cmd, BOOL animated) { if (orig_wf_vwa) orig_wf_vwa(self, _cmd, animated); wifi_nav_audit(self, "WFAirport"); }
static void my_sk_vwa(id self, SEL _cmd, BOOL animated) { if (orig_sk_vwa) orig_sk_vwa(self, _cmd, animated); wifi_nav_audit(self, "WFSettingsKit"); }

static void
try_wifi_nav_hooks(void)
{
	if (in_springboard) {
		return;
	}
	Class c;
	if (!done_wifi_nav_ap && (c = objc_getClass("APNetworksController")) != Nil) {
		done_wifi_nav_ap = YES;
		hook_one(c, "viewWillAppear:", "v20@0:8B16", (IMP)my_ap_vwa, (IMP *)&orig_ap_vwa);
	}
	if (!done_wifi_nav_wf && (c = objc_getClass("WFAirportViewController")) != Nil) {
		done_wifi_nav_wf = YES;
		hook_one(c, "viewWillAppear:", "v20@0:8B16", (IMP)my_wf_vwa, (IMP *)&orig_wf_vwa);
	}
	if (!done_wifi_nav_sk && (c = objc_getClass("WiFiSettings.WFSettingsKitViewController")) != Nil) {
		done_wifi_nav_sk = YES;
		hook_one(c, "viewWillAppear:", "v20@0:8B16", (IMP)my_sk_vwa, (IMP *)&orig_sk_vwa);
	}
}

/*
 * iOS 26.6.2 (23G90) MobilePhone / InCallService dialer fix:
 * Disassembly of +[TPNumberPadButton horizontalPadding] / verticalPadding / outerCircleDiameter proved:
 *   - Jump tables ONLY handle screenSize 1..11 (12 falls out to 0.0 pt padding -> squished touching circles!).
 *   - screenSize == 5 (6.1" OLED 390x844 / 393x852) gives exact native geometry:
 *     outerCircleDiameter = 78.0 pt, horizontalPadding = 12.0 pt, verticalPadding = 9.0 pt.
 *   - Both +[TPUIConfiguration screenSize] AND +[PHUIConfiguration screenSize] must be hooked.
 */
static BOOL in_phone_ui;
static BOOL done_tpui_screen, done_phui_screen;
static unsigned long long (*orig_tpui_screen_size)(id, SEL);
static unsigned long long (*orig_phui_screen_size)(id, SEL);

static unsigned long long
my_tpui_screen_size(id self, SEL _cmd)
{
	static int logged_tp;
	unsigned long long orig_v = orig_tpui_screen_size ? orig_tpui_screen_size(self, _cmd) : 0;
	if (logged_tp++ < 3) {
		say("dialer: +[TPUIConfiguration screenSize] orig=%llu -> 5 (78pt circle, 12pt hpad, 9pt vpad)", orig_v);
	}
	return 5ULL;
}

static unsigned long long
my_phui_screen_size(id self, SEL _cmd)
{
	static int logged_ph;
	unsigned long long orig_v = orig_phui_screen_size ? orig_phui_screen_size(self, _cmd) : 0;
	if (logged_ph++ < 3) {
		say("dialer: +[PHUIConfiguration screenSize] orig=%llu -> 5 (6.1\" 393pt)", orig_v);
	}
	return 5ULL;
}

static void
try_phone_ui_hooks(void)
{
	if (!done_tpui_screen) {
		Class cls = objc_getClass("TPUIConfiguration");
		if (cls != Nil) {
			Class meta = object_getClass(cls);
			Method m = class_getInstanceMethod(meta, sel_registerName("screenSize"));
			if (m != NULL) {
				done_tpui_screen = YES;
				const char *t = method_getTypeEncoding(m);
				hook_one(meta, "screenSize", t ? t : "Q16@0:8", (IMP)my_tpui_screen_size, (IMP *)&orig_tpui_screen_size);
			}
		}
	}
	if (!done_phui_screen) {
		Class cls = objc_getClass("PHUIConfiguration");
		if (cls != Nil) {
			Class meta = object_getClass(cls);
			Method m = class_getInstanceMethod(meta, sel_registerName("screenSize"));
			if (m != NULL) {
				done_phui_screen = YES;
				const char *t = method_getTypeEncoding(m);
				hook_one(meta, "screenSize", t ? t : "Q16@0:8", (IMP)my_phui_screen_size, (IMP *)&orig_phui_screen_size);
			}
		}
	}
}

static void
image_added(const struct mach_header *mh, intptr_t slide)
{
	(void)mh;
	(void)slide;
	if (in_phone_ui) {
		try_phone_ui_hooks();
		return;
	}
	try_airplane_hooks();
	if (in_springboard) {
		try_cc_hooks();
		if (!done_ct) {
			Class ct_cls = objc_getClass("CoreTelephonyClient");
			if (ct_cls != Nil) {
				done_ct = YES;
				hook_ct(ct_cls);
				hook_operator_name(ct_cls);
				say("SpringBoard CoreTelephonyClient hooked (QS dual-SIM switch)");
			}
		}
	} else {
		try_hooks();
		try_safari_container_hook();
		try_wifi_nav_hooks();
	}
}

/*
 * (12-11, all299) the Cellular / Personal Hotspot rows still went GREY a few minutes in (owner: at Settings' list refresh),
 * after all274 answered the CommCenter calls. Settings 27's SettingsApp.CellularTelephonyStateSnapshot (Preferences
 * +0x3b118, returned packed in x0) = airplaneModeEnabled (byte 0, from data settings), simIsMissing (byte 1, provider byte
 * +0x78), simIsRequired (2), basebandRadioModuleIsDead (3), cellularDataEnabled (4), simNotSupported (byte 5 = none of
 * provider bytes +0x48/+0x58/+0x68 set), personalHotspotState (6). The two SIM fields come from subscription state that
 * never arrives here (no CommCenter): at the refresh they say "SIM missing / not supported" -> rows grey. The SIM is real
 * and works (calls, SMS, data), so those two are fixed to false IN PLACE (two instructions, each checked first; iOS 27.0
 * 24A437's Preferences only). Airplane mode, the data switch and the hotspot state stay as Settings computes them.
 */
#include <mach/mach.h>
#include <libkern/OSCacheControl.h>

static void
keep_sim_fields(void)
{
	struct sim_patch { uint32_t off, was, now; const char *what; };
	static const struct sim_patch patch_23g90[] = {
		{ 0x1e6b8, 0x9a8913f8u, 0xaa1f03f8u, "simNotSupported 23G90 (csel x24 -> mov x24, xzr)" },
		{ 0x1e728, 0x9a9f116bu, 0xaa1f03ebu, "simIsMissing 23G90 (csel x11 -> mov x11, xzr)" },
	};
	static const struct sim_patch patch_24a437[] = {
		{ 0x3b25c, 0x9a8913f8u, 0xaa1f03f8u, "simNotSupported 24A437 (csel x24 -> mov x24, xzr)" },
		{ 0x3b2cc, 0x9a9f116bu, 0xaa1f03ebu, "simIsMissing 24A437 (csel x11 -> mov x11, xzr)" },
	};
	const struct sim_patch *patch = NULL;
	const struct mach_header *mh = NULL;

	for (uint32_t i = 0; i < _dyld_image_count(); i++) {
		const char *n = _dyld_get_image_name(i);
		size_t l = n ? strlen(n) : 0;

		if (l > 28 && strcmp(n + l - 28, "/Preferences.app/Preferences") == 0) {
			mh = _dyld_get_image_header(i);
			break;
		}
	}
	if (mh == NULL) {
		say("sim fields: Settings' executable not found: left alone");
		return;
	}
	if (*(const uint32_t *)((uintptr_t)mh + patch_23g90[0].off) == patch_23g90[0].was &&
	    *(const uint32_t *)((uintptr_t)mh + patch_23g90[1].off) == patch_23g90[1].was) {
		patch = patch_23g90;
	} else if (*(const uint32_t *)((uintptr_t)mh + patch_24a437[0].off) == patch_24a437[0].was &&
	    *(const uint32_t *)((uintptr_t)mh + patch_24a437[1].off) == patch_24a437[1].was) {
		patch = patch_24a437;
	} else {
		say("sim fields: neither 23G90 (+0x1e6b8=%08x) nor 24A437 (+0x3b25c=%08x) matched: NOTHING patched",
		    *(const uint32_t *)((uintptr_t)mh + patch_23g90[0].off),
		    *(const uint32_t *)((uintptr_t)mh + patch_24a437[0].off));
		return;
	}
	for (size_t k = 0; k < 2; k++) {
		uintptr_t a = (uintptr_t)mh + patch[k].off;
		vm_address_t page = (vm_address_t)a & ~(vm_address_t)(vm_page_size - 1);
		kern_return_t kr = vm_protect(mach_task_self(), page, vm_page_size, false, VM_PROT_READ | VM_PROT_WRITE | VM_PROT_COPY);

		if (kr != KERN_SUCCESS) {
			say("sim fields: %s: page not writable (%d)", patch[k].what, kr);
			continue;
		}
		*(volatile uint32_t *)a = patch[k].now;
		kr = vm_protect(mach_task_self(), page, vm_page_size, false, VM_PROT_READ | VM_PROT_EXECUTE);
		sys_icache_invalidate((void *)a, 4);
		say("sim fields: %s: patched%s", patch[k].what, kr == KERN_SUCCESS ? "" : " (protection not put back)");
	}
}

static void
reset_stale_ios27_cc_once(void)
{
	const char *dir = "/private/var/mobile/Library/ControlCenter";
	const char *marker = "/private/var/mobile/Library/ControlCenter/.d81_cc_reset_v2";
	static const char *const files[] = {
		"ControlsIconState.plist",
		"ControlsDesiredIconState.plist",
		"ControlsMigrationSettings.plist",
		"MigrationSettings.plist",
		"ModuleConfiguration.plist",
	};
	if (access(marker, F_OK) == 0) {
		return;
	}
	int removed = 0;
	for (size_t i = 0; i < sizeof(files) / sizeof(files[0]); i++) {
		char path[256];
		snprintf(path, sizeof(path), "%s/%s", dir, files[i]);
		if (unlink(path) == 0) {
			removed++;
			say("control center: removed stale iOS 27 config %s", files[i]);
		}
	}
	int fd = open(marker, O_WRONLY | O_CREAT | O_TRUNC, 0644);
	if (fd >= 0) {
		write(fd, "23G90\n", 6);
		close(fd);
	}
	say("control center: iOS 27 -> 23G90 config reset done (removed=%d)", removed);
}

__attribute__((constructor)) static void
hakios_cellular_init(void)
{
	const char *prog = getprogname();
	if (strcmp(prog, "ToggleCellularDataModeExtension") == 0) {
		say("built in (libhakios-cellular) in ToggleCellularDataModeExtension (CTServerConnection data interposers active)");
		return;
	}
	if (strcmp(prog, "MobilePhone") == 0 || strcmp(prog, "InCallService") == 0) {
		in_phone_ui = YES;
		try_phone_ui_hooks();
		_dyld_register_func_for_add_image(image_added);
		say("built in (libhakios-cellular) in %s (TPUIConfiguration screenSize hook %s)",
		    prog, done_tpui_screen ? "hooked" : "waiting");
		return;
	}
	in_springboard = strcmp(prog, "SpringBoard") == 0;
	if (in_springboard) {
		reset_stale_ios27_cc_once();
		dump_cc_dir("boot");
		try_cc_hooks();
		try_airplane_hooks();
		if (!done_ct) {
			Class ct_cls = objc_getClass("CoreTelephonyClient");
			if (ct_cls != Nil) {
				done_ct = YES;
				hook_ct(ct_cls);
				hook_operator_name(ct_cls);
				say("SpringBoard CoreTelephonyClient hooked at boot (QS dual-SIM switch)");
			}
		}
		_dyld_register_func_for_add_image(image_added);
		say("built in (libhakios-cellular) in SpringBoard (Control Center's cellular button %s)", done_cc ? "hooked" : "later");
		{
			/* (2026-12-15) a change of mobile data / airplane mode made in Settings: Control Center and the status bar follow */
			int token;

			notify_register_dispatch("com.ioshyper.cellular.mode", &token, dispatch_get_main_queue(), ^(int t) {
				@autoreleasepool {
					cellular_mode_changed();
				}
			});
			dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
				@autoreleasepool {
					hook_cell_entry();
				}
			});
			/*
			 * (2026-12-16) the SIM taken out or put in: sb_cellular.c publishes when bars, name or type change, and the
			 * modem may have said "not registered" before the empty slot was seen
			 */
			static dispatch_source_t watch;

			watch = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
			dispatch_source_set_timer(watch, dispatch_time(DISPATCH_TIME_NOW, 12 * (int64_t)NSEC_PER_SEC), 5 * NSEC_PER_SEC,
			    NSEC_PER_SEC);
			dispatch_source_set_event_handler(watch, ^{
				static bool was;
				bool now = no_service();

				if (now != was) {
					was = now;
					@autoreleasepool {
						statusbar_republish();
					}
				}
			});
			dispatch_resume(watch);
		}
		/*
		 * (2026-12-15) airplane mode as iOS kept it, to the kernel (a restart with it on stays in airplane mode); (2026-12-21)
		 * and mobile data off, as SpringBoard kept it
		 */
		dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
			@autoreleasepool {
				data_off_restore();
				airplane_follow_ios("SpringBoard started");
			}
		});
		return;
	}
	/* owned (no ARC here): they live as long as the process */
	ours = [[NSSet alloc] initWithObjects:@"cellular-data", @"personal-hotspot", nil];
	asked = [[NSMutableSet alloc] init];
	ct_seen = [[NSMutableSet alloc] init];
	/* (the carrier bundle looked up from the start: About's first question comes early) */
	dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ @autoreleasepool { find_carrier_bundle(); } });
	try_hooks();
	try_safari_container_hook();
	try_wifi_nav_hooks();
	try_airplane_hooks();
	_dyld_register_func_for_add_image(image_added);
	say("built in (libhakios-cellular) in %s (capabilities %s)", getprogname(), done_caps ? "hooked" : "later");
	/* (12-01) the Cellular / Personal Hotspot rows, described when they change and kept usable -- Settings only */
	if (strcmp(getprogname(), "Preferences") == 0) {
		start_row_watch();
		keep_sim_fields();
		dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
			@autoreleasepool {
				UIScreen *sc = [UIScreen mainScreen];
				CGRect b = sc.bounds, nb = sc.nativeBounds;
				say("screen: bounds=%.0fx%.0f scale=%.1f native=%.0fx%.0f nativeScale=%.1f",
				    b.size.width, b.size.height, sc.scale, nb.size.width, nb.size.height, sc.nativeScale);
			}
		});
	}
}


/*
 * (12-09, all274) Settings 27 asks CommCenter through CoreTelephony's C calls (CTServerConnection), not CoreTelephonyClient:
 * its CellularTelephonyStateSnapshot comes from the bytes these three fill. With no CommCenter each one errs, the bytes stay 0,
 * and the snapshot says "not available": the Cellular and Personal Hotspot rows go at Settings' next refresh. Interposed by
 * dyld (this library is inserted): the real call first, and when it errs, success with what a working phone answers.
 */
typedef struct { int32_t domain; int32_t error; } hk_ct_error_t;
extern hk_ct_error_t _CTServerConnectionGetCellularDataSettings(void *, uint8_t *, uint8_t *, uint8_t *) __attribute__((weak_import));
extern hk_ct_error_t _CTServerConnectionGetCellularDataIsEnabled(void *, uint8_t *) __attribute__((weak_import));
extern hk_ct_error_t _CTServerConnectionSetCellularDataIsEnabled(void *, uint8_t) __attribute__((weak_import));
extern hk_ct_error_t _CTServerConnectionGetRadioModuleIsDead(void *, uint8_t *) __attribute__((weak_import));
extern hk_ct_error_t _CTServerConnectionIsUserIdentityModuleRequired(void *, uint8_t *) __attribute__((weak_import));

static void
hk_ct_said(const char *call, hk_ct_error_t real, const char *answer)
{
	static int told[5];
	static int32_t last[5] = { -1, -1, -1, -1, -1 };
	int i = call[0] == 'd' ? 0 : call[0] == 'r' ? 1 : call[0] == 's' ? 2 : call[0] == 'g' ? 3 : 4;

	if (told[i] < 4 || real.domain != last[i]) {
		told[i]++;
		last[i] = real.domain;
		say("CT: %s -> err %d/%d: %s", call, real.domain, real.error, answer);
	}
}

static hk_ct_error_t
hk_ct_data_is_enabled(void *conn, uint8_t *enabled)
{
	hk_ct_error_t r = _CTServerConnectionGetCellularDataIsEnabled(conn, enabled);

	if (r.domain == 0) {
		hk_ct_said("get data enabled", r, "CommCenter's own answer");
		return r;
	}
	uint8_t on = data_switch_on() ? 1 : 0;
	if (enabled != NULL) *enabled = on;
	hk_ct_said("get data enabled", r, on ? "answered here (1)" : "answered here (0)");
	return (hk_ct_error_t){ 0, 0 };
}

static hk_ct_error_t
hk_ct_set_data_is_enabled(void *conn, uint8_t enabled)
{
	data_switch_set(enabled != 0, "CTServerConnectionSetCellularDataIsEnabled");
	hk_ct_error_t r = _CTServerConnectionSetCellularDataIsEnabled(conn, enabled);
	hk_ct_said("wset data enabled", r, enabled ? "set ON here" : "set OFF here");
	return (hk_ct_error_t){ 0, 0 };
}

static hk_ct_error_t
hk_ct_data_settings(void *conn, uint8_t *a, uint8_t *b, uint8_t *c)
{
	hk_ct_error_t r = _CTServerConnectionGetCellularDataSettings(conn, a, b, c);

	if (r.domain == 0) {
		hk_ct_said("data settings", r, "CommCenter's own answer");
		return r;
	}
	/*
	 * (2026-12-15) b = mobile data on, c = airplane mode (Settings' snapshot, Preferences +0x3b27c..0x3b2e8: byte 4
	 * cellularDataEnabled from b, byte 0 airplaneModeEnabled from c): from kern.hakios.cellular_mode, no longer fixed at 1 / 0
	 */
	int mode = kernel_mode();
	uint8_t on = (mode & MODE_DATA_OFF) ? 0 : 1, airplane = (mode & MODE_AIRPLANE) ? 1 : 0;

	if (a != NULL) *a = 1;
	if (b != NULL) *b = on;
	if (c != NULL) *c = airplane;
	hk_ct_said("data settings", r, on && !airplane ? "answered here (1 1 0)" : !on && !airplane ? "answered here (1 0 0)" :
	    on ? "answered here (1 1 1)" : "answered here (1 0 1)");
	return (hk_ct_error_t){ 0, 0 };
}

static hk_ct_error_t
hk_ct_radio_dead(void *conn, uint8_t *dead)
{
	hk_ct_error_t r = _CTServerConnectionGetRadioModuleIsDead(conn, dead);

	if (r.domain == 0) {
		hk_ct_said("radio dead", r, "CommCenter's own answer");
		return r;
	}
	if (dead != NULL) *dead = 0;
	hk_ct_said("radio dead", r, "answered here (alive)");
	return (hk_ct_error_t){ 0, 0 };
}

static hk_ct_error_t
hk_ct_sim_required(void *conn, uint8_t *required)
{
	hk_ct_error_t r = _CTServerConnectionIsUserIdentityModuleRequired(conn, required);

	if (r.domain == 0) {
		hk_ct_said("sim required", r, "CommCenter's own answer");
		return r;
	}
	if (required != NULL) *required = 1;
	hk_ct_said("sim required", r, "answered here (yes)");
	return (hk_ct_error_t){ 0, 0 };
}

/*
 * (12-11, all300) with all299 Cellular stays, Personal Hotspot alone still goes grey (owner). Its snapshot field
 * (personalHotspotState) = unavailable when Netrb's global service state (first word) is below 1022 or its second word
 * is 4; 1022 = off, 1023 = on (Preferences +0x3b20c..0x3b2ac). Netrb answers "unavailable" here (no CommCenter behind
 * it). The real answer first; when it says unavailable, "off" instead (the Hotspot pane is our own, display-only).
 */
extern int _NETRBClientGetGlobalServiceState(void *, uint32_t *, uint32_t *) __attribute__((weak_import));

static int
hk_netrb_state(void *client, uint32_t *state, uint32_t *detail)
{
	static int told;
	static uint32_t last_state = 0xffffffffu, last_detail = 0xffffffffu;
	int r = _NETRBClientGetGlobalServiceState(client, state, detail);
	uint32_t s = state != NULL ? *state : 0, d = detail != NULL ? *detail : 0;
	bool fix = state != NULL && (s < 1022 || (detail != NULL && d == 4));

	if (fix) {
		*state = 1022;
		if (detail != NULL && d == 4) {
			*detail = 0;
		}
	}
	if (told < 3 || s != last_state || d != last_detail) {
		told++;
		last_state = s;
		last_detail = d;
		say("NETRB: hotspot state %u/%u (ret %d): %s", s, d, r, fix ? "answered here (off)" : "Netrb's own answer");
	}
	return r;
}

/*
 * (2026-12-15) About's "Modem Firmware" row is MobileGestalt's BasebandFirmwareVersion: nil here (no baseband daemon). When
 * the real answer is nil, the modem's own revision instead (kern.hakios.cellular_fw, read by the kernel from the modem).
 * Asked by name or by its hidden key, base64(MD5("MGCopyAnswer" + name))[:22].
 */
extern CFTypeRef MGCopyAnswer(CFStringRef, CFDictionaryRef) __attribute__((weak_import));
extern CFTypeRef MGCopyAnswerWithError(CFStringRef, CFDictionaryRef, int *) __attribute__((weak_import));

static CFTypeRef
hk_mg_firmware(CFStringRef question)
{
	static int told;
	char fw[256] = "";
	size_t n = sizeof(fw) - 1;

	if (question == NULL || (CFStringCompare(question, CFSTR("BasebandFirmwareVersion"), 0) != kCFCompareEqualTo &&
	    CFStringCompare(question, CFSTR("PQzmRjKVMistuIVsqs6QXA"), 0) != kCFCompareEqualTo)) {
		return NULL;
	}
	if (sysctlbyname("kern.hakios.cellular_fw", fw, &n, NULL, 0) != 0 || fw[0] == 0) {
		if (told++ < 3) say("About: Modem Firmware asked, the modem's revision not known yet");
		return NULL;
	}
	if (told++ < 3) say("About: Modem Firmware answered here: %s", fw);
	return CFStringCreateWithCString(kCFAllocatorDefault, fw, kCFStringEncodingUTF8);
}

/* the modem's revision as About shows it: its last part ("MPSS.DE.9.0-01805.10") when there is one */
static CFStringRef
hk_fw_short(void)
{
	char fw[256] = "";
	size_t n = sizeof(fw) - 1;
	const char *last;

	if (sysctlbyname("kern.hakios.cellular_fw", fw, &n, NULL, 0) != 0 || fw[0] == 0) {
		return NULL;
	}
	last = strrchr(fw, ':');
	if (last != NULL && strncmp(last + 1, "MPSS", 4) == 0) {
		return CFStringCreateWithCString(kCFAllocatorDefault, last + 1, kCFStringEncodingUTF8);
	}
	return CFStringCreateWithCString(kCFAllocatorDefault, fw, kCFStringEncodingUTF8);
}

/*
 * About's "Modem Firmware" is _CTServerConnectionCopyFirmwareVersion (AboutSettings looks it up by name): CommCenter's
 * answer first; when it errs or gives nothing, the modem's own revision (short form)
 */
extern hk_ct_error_t _CTServerConnectionCopyFirmwareVersion(void *, CFStringRef *) __attribute__((weak_import));

static hk_ct_error_t
hk_ct_firmware(void *conn, CFStringRef *version)
{
	static int told;
	hk_ct_error_t r = _CTServerConnectionCopyFirmwareVersion(conn, version);
	CFStringRef mine;

	if (r.domain == 0 && version != NULL && *version != NULL && CFStringGetLength(*version) > 0) {
		if (told++ < 2) say("About: Modem Firmware: CommCenter's own answer");
		return r;
	}
	if (version == NULL || (mine = hk_fw_short()) == NULL) {
		if (told++ < 2) say("About: Modem Firmware asked (err %d/%d): the modem's revision not known", r.domain, r.error);
		return r;
	}
	if (*version != NULL) CFRelease(*version);
	*version = mine;
	if (told++ < 2) say("About: Modem Firmware answered here (CommCenter err %d/%d)", r.domain, r.error);
	return (hk_ct_error_t){ 0, 0 };
}

/* an empty string counts as no answer (BasebandFirmwareVersion may be "" with no baseband daemon) */
static CFTypeRef
hk_mg_or_firmware(CFTypeRef r, CFStringRef question)
{
	if (r != NULL && CFGetTypeID(r) == CFStringGetTypeID() && CFStringGetLength((CFStringRef)r) == 0) {
		CFTypeRef mine = hk_mg_firmware(question);

		if (mine != NULL) {
			CFRelease(r);
			return mine;
		}
	}
	return r;
}

static CFTypeRef
hk_mg_copy_answer(CFStringRef question, CFDictionaryRef options)
{
	CFTypeRef r = MGCopyAnswer(question, options);

	if (r == NULL) r = hk_mg_firmware(question);
	return hk_mg_or_firmware(r, question);
}

static CFTypeRef
hk_mg_copy_answer_err(CFStringRef question, CFDictionaryRef options, int *error)
{
	CFTypeRef r = MGCopyAnswerWithError(question, options, error);

	if (r == NULL && (r = hk_mg_firmware(question)) != NULL && error != NULL) {
		*error = 0;
	}
	return hk_mg_or_firmware(r, question);
}

/*
 * About adds its SEID row when MobileGestalt says the phone has a
 * secure element (Apple Pay's chip). Answered YES for the About page's own question only: no number is made up (the row's
 * detail page asks the NFC daemon, which is not here, and stays empty), and nothing else (Wallet) is told there is one.
 */
extern bool MGGetBoolAnswer(CFStringRef) __attribute__((weak_import));
extern CFDictionaryRef MGCopyMultipleAnswers(CFArrayRef, CFDictionaryRef) __attribute__((weak_import));
extern bool MobileGestalt_get_cellularDataCapability(void *) __attribute__((weak_import));
extern bool MobileGestalt_get_personalHotspotCapability(void *) __attribute__((weak_import));
extern bool MobileGestalt_get_telephonyCapability(void *) __attribute__((weak_import));
extern int sandbox_container_path_for_pid(pid_t, char *, size_t) __attribute__((weak_import));

static bool hk_mg_cellular_data_cap(void *dev) { (void)dev; return true; }
static bool hk_mg_hotspot_cap(void *dev) { (void)dev; return true; }
static bool hk_mg_telephony_cap(void *dev) { (void)dev; return true; }

static CFDictionaryRef
hk_mg_copy_multiple(CFArrayRef questions, CFDictionaryRef options)
{
	CFDictionaryRef r = MGCopyMultipleAnswers(questions, options);
	if (questions == NULL) {
		return r;
	}
	CFIndex n = CFArrayGetCount(questions);
	bool want_arm64e = false;
	for (CFIndex i = 0; i < n; i++) {
		CFTypeRef q = CFArrayGetValueAtIndex(questions, i);
		if (q != NULL && CFGetTypeID(q) == CFStringGetTypeID() && CFEqual((CFStringRef)q, CFSTR("arm64e"))) {
			want_arm64e = true;
			break;
		}
	}
	if (!want_arm64e) {
		return r;
	}
	CFMutableDictionaryRef m = r != NULL
	    ? CFDictionaryCreateMutableCopy(NULL, 0, r)
	    : CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	if (r != NULL) {
		CFRelease(r);
	}
	if (m != NULL) {
		CFDictionarySetValue(m, CFSTR("arm64e"), kCFBooleanTrue);
	}
	return m;
}

static int
hk_sandbox_container_path_for_pid(pid_t pid, char *buffer, size_t bufsize)
{
	if (buffer != NULL && bufsize > 0) {
		buffer[0] = '\0';
	}
	int rc = sandbox_container_path_for_pid(pid, buffer, bufsize);
	if (rc == 0 && !in_springboard && pid == getpid() &&
	    (buffer == NULL || bufsize == 0 || buffer[0] != '/')) {
		static int said_sb;
		if (said_sb++ < 3) {
			say("sandbox_container_path_for_pid(self): untouched buffer -> ESRCH (SafariCore LS fallback)");
		}
		errno = ESRCH;
		return -1;
	}
	return rc;
}

static bool
hk_mg_bool(CFStringRef question)
{
	bool r = MGGetBoolAnswer(question);

	if (!r && question != NULL) {
		if (CFEqual(question, CFSTR("cellular-data")) || CFEqual(question, CFSTR("personal-hotspot")) ||
		    CFEqual(question, CFSTR("telephony")) || CFEqual(question, CFSTR("cellular-telephony-capability")) ||
		    CFEqual(question, CFSTR("DeviceSupportsDualSIM")) || CFEqual(question, CFSTR("dual-sim")) ||
		    CFEqual(question, CFSTR("arm64e"))) {
			return true;
		}
		if (CFEqual(question, CFSTR("SecureElement")) && from_about(__builtin_return_address(0))) {
			static int said;

			if (said++ < 2) say("About: SecureElement answered YES for the About page (the SEID row)");
			return true;
		}
	}
	return r;
}

__attribute__((used)) static struct { const void *replacement, *replacee; } hk_ct_interpose[] __attribute__((section("__DATA,__interpose"))) = {
	{ (const void *)hk_ct_data_settings, (const void *)_CTServerConnectionGetCellularDataSettings },
	{ (const void *)hk_ct_data_is_enabled, (const void *)_CTServerConnectionGetCellularDataIsEnabled },
	{ (const void *)hk_ct_set_data_is_enabled, (const void *)_CTServerConnectionSetCellularDataIsEnabled },
	{ (const void *)hk_ct_radio_dead, (const void *)_CTServerConnectionGetRadioModuleIsDead },
	{ (const void *)hk_ct_sim_required, (const void *)_CTServerConnectionIsUserIdentityModuleRequired },
	{ (const void *)hk_netrb_state, (const void *)_NETRBClientGetGlobalServiceState },
	{ (const void *)hk_ct_firmware, (const void *)_CTServerConnectionCopyFirmwareVersion },
	{ (const void *)hk_mg_bool, (const void *)MGGetBoolAnswer },
	{ (const void *)hk_mg_copy_answer, (const void *)MGCopyAnswer },
	{ (const void *)hk_mg_copy_answer_err, (const void *)MGCopyAnswerWithError },
	{ (const void *)hk_mg_copy_multiple, (const void *)MGCopyMultipleAnswers },
	{ (const void *)hk_mg_cellular_data_cap, (const void *)MobileGestalt_get_cellularDataCapability },
	{ (const void *)hk_mg_hotspot_cap, (const void *)MobileGestalt_get_personalHotspotCapability },
	{ (const void *)hk_mg_telephony_cap, (const void *)MobileGestalt_get_telephonyCapability },
	{ (const void *)hk_sandbox_container_path_for_pid, (const void *)sandbox_container_path_for_pid },
};

/* (2026-12-15) the carrier name for Abouts equipment info: as the About pages own carrier row */
static NSString *
about_carrier_name(void)
{
	return bundle_carrier_name ?: modem_operator();
}
