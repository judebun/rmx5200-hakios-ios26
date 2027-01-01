/*
 * libhakios-sms.dylib (D81 / iOS 26.6.2 23G90 Dual-SIM):
 *   - Receives SMS from BOTH SIM 1 (slot 0) and SIM 2 (slot 1) via /dev/hakios-sms ("R <time> <hex> [<slot>]")
 *   - Fixes iOS 26.6.2 CTMessage bugs:
 *       1. Sets [CTMessage setMessageType:1] (CTMessageTypeSMS) so _convertCTMessageToDictionary: sets Type="SMS"
 *          instead of "Unknown" (-[CTMessage init] leaves messageType=0 and addText: does not change it!).
 *       2. Sets [CTMessage setReplyEnabled:YES] so chats are not marked Read-Only.
 *       3. Derives real SIM ISO country code from kern.hakios.cellular_mcc / cellular_sim2_mcc (460 -> "cn")
 *          instead of hardcoded "ch" (Switzerland), and sets [CTMessage setCountryCode:cc].
 *       4. Populates missing dictionary keys (Type, CountryCode, SendEnabled, OriginatedDeviceNumber,
 *          OriginatedDeviceSIM) when CommCenter isn't running.
 *       5. Logs real 23G90 completion block args (BOOL success, NSString *guid, BOOL checkingSpam) and
 *          traces _processReceivedSMSMessage: so any BlastDoor/IMDaemonCore failure is immediately visible.
 *   - Uses __DATA,__interpose for sandbox_check in MessagesBlastDoorService / HubbleBlastDoorService /
 *     UnknownSendersBlastDoorService / MessagesAirlockService (no ElleKit required).
 */
#import <Foundation/Foundation.h>
#import <objc/message.h>
#import <objc/runtime.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <string.h>
#include <sys/sysctl.h>
#include <unistd.h>

@interface NSObject (HKSMSPrivate)
+ (id)sharedAccountController;
- (id)anySessionForServiceName:(NSString *)name;
@end

static void
say(const char *format, ...)
{
	static int said;
	char line[1000];
	int n = snprintf(line, sizeof(line), "hakios-sms: %s[%d]: ", getprogname(), getpid());
	va_list ap;

	if (said++ > 500) {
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

static id
get(id object, const char *name)
{
	SEL sel = sel_registerName(name);

	return [object respondsToSelector:sel] ? ((id (*)(id, SEL))objc_msgSend)(object, sel) : nil;
}

static id
sms_session(void)
{
	Class controller = objc_getClass("IMDAccountController");

	return controller ? [[controller sharedAccountController] anySessionForServiceName:@"SMS"] : nil;
}

static NSString *
kernel_string_sysctl(const char *name)
{
	char buf[64] = "";
	size_t sz = sizeof(buf) - 1;
	if (sysctlbyname(name, buf, &sz, NULL, 0) == 0 && buf[0] != '\0') {
		return [NSString stringWithUTF8String:buf];
	}
	return nil;
}

static int
kernel_int_sysctl(const char *name)
{
	int v = 0;
	size_t sz = sizeof(v);
	return sysctlbyname(name, &v, &sz, NULL, 0) == 0 ? v : 0;
}

static NSString *
iso_country_for_slot(unsigned slot)
{
	int mcc = kernel_int_sysctl(slot == 1 ? "kern.hakios.cellular_sim2_mcc" : "kern.hakios.cellular_mcc");
	if (mcc == 0) {
		mcc = kernel_int_sysctl("kern.hakios.cellular_mcc");
	}
	switch (mcc) {
	case 460: return @"cn";
	case 454: return @"hk";
	case 455: return @"mo";
	case 466: return @"tw";
	case 310: case 311: case 312: case 313: case 316: return @"us";
	case 440: case 441: return @"jp";
	case 450: return @"kr";
	case 234: case 235: return @"gb";
	case 228: return @"ch";
	default:  return @"cn";
	}
}

static NSString *
my_number_for_slot(unsigned slot)
{
	NSString *num = kernel_string_sysctl(slot == 1 ? "kern.hakios.cellular_sim2_number" : "kern.hakios.cellular_sim1_number");
	if (num.length > 0) return num;
	return kernel_string_sysctl("kern.hakios.cellular_sim1_number");
}

static NSString *
sim_id_for_slot(unsigned slot)
{
	return slot == 1 ? @"hakios-sim-2" : @"hakios-sim-1";
}

/* ---- GSM 03.40 ---------------------------------------------------------------------------------------------------- */

static NSString *const gsm7_basic = @"@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà";

static unichar
gsm7_ext(unsigned c)
{
	switch (c) {
	case 0x0a: return '\f';
	case 0x14: return '^';
	case 0x28: return '{';
	case 0x29: return '}';
	case 0x2f: return '\\';
	case 0x3c: return '[';
	case 0x3d: return '~';
	case 0x3e: return ']';
	case 0x40: return '|';
	case 0x65: return 0x20ac;      /* € */
	}
	return '?';
}

static NSString *
gsm7(const uint8_t *data, size_t size, unsigned count, unsigned skip_bits)
{
	NSMutableString *out = [NSMutableString string];
	BOOL escape = NO;

	for (unsigned i = 0; i < count; i++) {
		unsigned bit = skip_bits + 7 * i, byte = bit / 8, shift = bit % 8;
		unsigned v;

		if (byte >= size) {
			break;
		}
		v = data[byte] >> shift;
		if (shift > 1 && byte + 1 < size) {
			v |= (unsigned)data[byte + 1] << (8 - shift);
		}
		v &= 0x7f;
		if (escape) {
			unichar u = gsm7_ext(v);
			[out appendString:[NSString stringWithCharacters:&u length:1]];
			escape = NO;
		} else if (v == 0x1b) {
			escape = YES;
		} else if (v < gsm7_basic.length) {
			unichar u = [gsm7_basic characterAtIndex:v];
			[out appendString:[NSString stringWithCharacters:&u length:1]];
		}
	}
	return out;
}

static NSString *
semi_octets(const uint8_t *data, size_t bytes, unsigned digits)
{
	NSMutableString *s = [NSMutableString string];

	for (size_t i = 0; i < bytes && s.length < digits; i++) {
		unsigned lo = data[i] & 15, hi = data[i] >> 4;

		if (lo < 10) [s appendFormat:@"%u", lo];
		if (s.length < digits && hi < 10) [s appendFormat:@"%u", hi];
	}
	return s;
}

static unsigned
bcd(uint8_t b)
{
	return (b & 15) * 10 + (b >> 4);
}

@interface HKSMS : NSObject
@property (copy) NSString *sender, *text;
@property (strong) NSDate *date;
@property BOOL alphanumeric;
@property unsigned ref, part, parts, slot;
@end
@implementation HKSMS
@end

static HKSMS *
decode(NSData *pdu_data, unsigned slot)
{
	const uint8_t *p = pdu_data.bytes;
	size_t size = pdu_data.length, at = 0;
	HKSMS *m = [HKSMS new];
	m.slot = slot;

	if (size < 13) return nil;
	uint8_t first = p[at++];
	if ((first & 3) != 0) return nil;              /* SMS-DELIVER only */
	unsigned digits = p[at], ton = p[at + 1], bytes = (digits + 1) / 2;
	if (at + 2 + bytes > size) return nil;
	if (((ton >> 4) & 7) == 5) {
		m.sender = gsm7(p + at + 2, bytes, digits * 4 / 7, 0);
		m.alphanumeric = YES;
	} else {
		m.sender = [(((ton >> 4) & 7) == 1 ? @"+" : @"") stringByAppendingString:semi_octets(p + at + 2, bytes, digits)];
	}
	at += 2 + bytes;
	if (at + 2 + 7 + 1 > size) return nil;
	uint8_t dcs = p[at + 1];
	const uint8_t *ts = p + at + 2;
	{
		NSDateComponents *c = [NSDateComponents new];
		int quarters = (int)bcd(ts[6] & 0xf7);

		c.year = 2000 + bcd(ts[0]); c.month = bcd(ts[1]); c.day = bcd(ts[2]);
		c.hour = bcd(ts[3]); c.minute = bcd(ts[4]); c.second = bcd(ts[5]);
		c.timeZone = [NSTimeZone timeZoneForSecondsFromGMT:(ts[6] & 8 ? -1 : 1) * quarters * 15 * 60];
		m.date = [[NSCalendar calendarWithIdentifier:NSCalendarIdentifierGregorian] dateFromComponents:c] ?: [NSDate date];
	}
	at += 9;
	unsigned udl = p[at++];
	const uint8_t *ud = p + at;
	size_t ud_size = size - at;
	unsigned header = 0;
	if ((first & 0x40) && ud_size > 0) {
		header = ud[0] + 1u;
		for (unsigned i = 1; i + 1 < header && i + 1 < ud_size;) {
			unsigned iei = ud[i], n = ud[i + 1];

			if (iei == 0 && n == 3 && i + 4 < ud_size) {
				m.ref = ud[i + 2]; m.parts = ud[i + 3]; m.part = ud[i + 4];
			} else if (iei == 8 && n == 4 && i + 5 < ud_size) {
				m.ref = (unsigned)ud[i + 2] << 8 | ud[i + 3]; m.parts = ud[i + 4]; m.part = ud[i + 5];
			}
			i += 2 + n;
		}
	}
	unsigned alphabet = (dcs & 0xc0) == 0 || (dcs & 0xc0) == 0x40 ? (dcs >> 2) & 3 : ((dcs & 0xf0) == 0xf0 ? (dcs >> 2) & 1 : 0);
	if (alphabet == 0) {
		unsigned skip = header ? (header * 8 + 6) / 7 : 0;
		m.text = gsm7(ud, ud_size, udl > skip ? udl - skip : 0, skip * 7);
	} else if (alphabet == 2) {
		size_t end = MIN((size_t)udl, ud_size);
		m.text = end > header ? [[NSString alloc] initWithBytes:ud + header length:(end - header) & ~1u
		    encoding:NSUTF16BigEndianStringEncoding] : @"";
	} else {
		m.text = @"(data message)";
	}
	return m;
}

static NSMutableDictionary<NSString *, NSMutableDictionary<NSNumber *, HKSMS *> *> *pending;

static HKSMS *
assemble(HKSMS *m)
{
	if (m.parts <= 1) return m;
	NSString *key = [NSString stringWithFormat:@"%u/%@/%u/%u", m.slot, m.sender, m.ref, m.parts];
	NSMutableDictionary *have = pending[key] ?: (pending[key] = [NSMutableDictionary dictionary]);
	have[@(m.part)] = m;
	if (have.count < m.parts) return nil;
	NSMutableString *text = [NSMutableString string];
	for (unsigned i = 1; i <= m.parts; i++) {
		[text appendString:((HKSMS *)have[@(i)]).text ?: @""];
	}
	HKSMS *whole = have[@1] ?: m;
	whole.text = text;
	whole.parts = 1;
	[pending removeObjectForKey:key];
	return whole;
}

/* ---- receiving: to the SMS service ------------------------------------------------------------------------------- */

static unsigned next_id = 900000;

static NSString *
im_const_str(const char *sym)
{
	void *p = dlsym(RTLD_DEFAULT, sym);
	if (p == NULL) return nil;
	__unsafe_unretained NSString *s = *(NSString * __unsafe_unretained *)p;
	return [s isKindOfClass:[NSString class]] ? s : nil;
}

static void
deliver(HKSMS *m)
{
	id session = sms_session();
	Class ctmessage = objc_getClass("CTMessage"), ctnumber = objc_getClass("CTPhoneNumber");
	SEL convert = sel_registerName("_convertCTMessageToDictionary:requiresUpload:");
	SEL process27 = sel_registerName("_processReceivedDictionary:storageContext:receivedViaRelay:withCompletionBlock:");
	SEL process16 = sel_registerName("_processReceivedDictionary:storageContext:withCompletionBlock:");
	BOOL has27 = [session respondsToSelector:process27], has16 = [session respondsToSelector:process16];
	NSString *cc = iso_country_for_slot(m.slot);
	NSString *sender = m.sender;

	/* Normalize 11-digit Chinese mobile numbers delivered with National TON (0xa1) to E.164 (+86...) so they thread cleanly */
	if (!m.alphanumeric && [cc isEqualToString:@"cn"] && sender.length == 11 && [sender hasPrefix:@"1"]) {
		sender = [@"+86" stringByAppendingString:sender];
	}

	say("received on SIM %u from %s (norm %s, cc=%s, %lu characters)", m.slot + 1,
	    m.sender.UTF8String, sender.UTF8String, cc.UTF8String, (unsigned long)m.text.length);
	if (session == nil || ctmessage == Nil || ctnumber == Nil || !(has27 || has16) || ![session respondsToSelector:convert]) {
		say("NOT DELIVERED: session %s (%s), CTMessage %s, CTPhoneNumber %s, receive %s", session ? "there" : "MISSING",
		    session ? class_getName(object_getClass(session)) : "-", ctmessage ? "there" : "MISSING", ctnumber ? "there" : "MISSING",
		    has27 ? "27" : has16 ? "16" : "MISSING");
		return;
	}
	@try {
		id number = ((id (*)(id, SEL, id, id))objc_msgSend)(ctnumber, sel_registerName("phoneNumberWithDigits:countryCode:"), sender, cc);
		id message = ((id (*)(id, SEL, id))objc_msgSend)([ctmessage alloc], sel_registerName("initWithDate:"), m.date);

		if (m.alphanumeric) {
			((void (*)(id, SEL, BOOL))objc_msgSend)(number, sel_registerName("setIsShortCode:"), YES);
		}
		((void (*)(id, SEL, id))objc_msgSend)(message, sel_registerName("setSender:"), number);
		((void (*)(id, SEL, id))objc_msgSend)(message, sel_registerName("addText:"), m.text);
		((void (*)(id, SEL, unsigned))objc_msgSend)(message, sel_registerName("setMessageId:"), next_id++);
		/* Critical 23G90 fix: -[CTMessage init] leaves messageType=0 (Unknown) and replyEnabled=NO! */
		if ([message respondsToSelector:sel_registerName("setMessageType:")]) {
			((void (*)(id, SEL, int))objc_msgSend)(message, sel_registerName("setMessageType:"), 1);
		}
		if ([message respondsToSelector:sel_registerName("setReplyEnabled:")]) {
			((void (*)(id, SEL, BOOL))objc_msgSend)(message, sel_registerName("setReplyEnabled:"), YES);
		}
		if ([message respondsToSelector:sel_registerName("setCountryCode:")]) {
			((void (*)(id, SEL, id))objc_msgSend)(message, sel_registerName("setCountryCode:"), cc);
		}
		bool upload = false;
		NSDictionary *dictionary = ((id (*)(id, SEL, id, bool *))objc_msgSend)(session, convert, message, &upload);
		if (dictionary == nil) {
			say("NOT DELIVERED: the session made no dictionary of it");
			return;
		}
		NSMutableDictionary *md = [dictionary mutableCopy];
		NSString *kType = im_const_str("IMDCTMessageDictionaryTypeKey");
		NSString *vSMS  = im_const_str("IMDCTMessageDictionaryTypeSMS");
		NSString *kCC   = im_const_str("IMDCTMessageDictionaryCountryCodeKey");
		NSString *kSend = im_const_str("IMDCTMessageDictionarySendEnabledKey");
		if (kType && vSMS) md[kType] = vSMS;
		if (kCC) md[kCC] = cc;
		if (kSend) md[kSend] = @YES;

		say("dict ready: keys=%lu type=%s cc=%s",
		    (unsigned long)md.count,
		    kType && md[kType] ? [[md[kType] description] UTF8String] : "?",
		    kCC && md[kCC] ? [[md[kCC] description] UTF8String] : "?");

		unsigned handed = next_id - 1;
		NSString *senderCopy = [sender copy];
		void (^verify_store)(NSString *) = ^(NSString *guid) {
			if (guid == nil) return;
			dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(1 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
				@try {
					Class msCls = objc_getClass("IMDMessageStore");
					id ms = (msCls && [msCls respondsToSelector:sel_registerName("sharedInstance")])
					    ? ((id (*)(id, SEL))objc_msgSend)(msCls, sel_registerName("sharedInstance")) : nil;
					id msg = (ms && [ms respondsToSelector:sel_registerName("messageWithGUID:")])
					    ? ((id (*)(id, SEL, id))objc_msgSend)(ms, sel_registerName("messageWithGUID:"), guid) : nil;
					Class crCls = objc_getClass("IMDChatRegistry");
					id cr = (crCls && [crCls respondsToSelector:sel_registerName("sharedInstance")])
					    ? ((id (*)(id, SEL))objc_msgSend)(crCls, sel_registerName("sharedInstance")) : nil;
					id chats = (cr && [cr respondsToSelector:sel_registerName("allExistingChatsWithIdentifier:style:")])
					    ? ((id (*)(id, SEL, id, unsigned char))objc_msgSend)(cr, sel_registerName("allExistingChatsWithIdentifier:style:"), senderCopy, '-') : nil;
					id ch0 = ([chats isKindOfClass:[NSArray class]] && [(NSArray *)chats count] > 0) ? chats[0] : nil;
					id cguid = ch0 ? get(ch0, "guid") : nil;
					long filt = (ch0 && [ch0 respondsToSelector:sel_registerName("isFiltered")])
					    ? ((long (*)(id, SEL))objc_msgSend)(ch0, sel_registerName("isFiltered")) : -1;
					BOOL bh = (ch0 && [ch0 respondsToSelector:sel_registerName("isBlackholed")])
					    ? ((BOOL (*)(id, SEL))objc_msgSend)(ch0, sel_registerName("isBlackholed")) : NO;
					say("verify sms.db msg %u: stored=%d chats=%lu chat=%s filtered=%ld blackholed=%d",
					    handed, msg != nil ? 1 : 0,
					    (unsigned long)([chats isKindOfClass:[NSArray class]] ? [(NSArray *)chats count] : 0),
					    cguid ? [[cguid description] UTF8String] : "nil", filt, bh ? 1 : 0);
				} @catch (NSException *e) {
					say("verify sms.db exception: %s", e.reason.UTF8String ?: "?");
				}
			});
		};
		if (has27) {
			void (^done27)(BOOL, NSString *, BOOL) = ^(BOOL ok, NSString *guid, BOOL spam) {
				say("the SMS service is done with message %u: ok=%d guid=%s spam=%d",
				    handed, ok ? 1 : 0, guid ? guid.UTF8String : "nil", spam ? 1 : 0);
				verify_store(guid);
			};
			((void (*)(id, SEL, id, id, BOOL, id))objc_msgSend)(session, process27, md, nil, NO, done27);
		} else {
			void (^done16)(BOOL, NSString *, BOOL) = ^(BOOL ok, NSString *guid, BOOL spam) {
				say("the SMS service is done with message %u: ok=%d guid=%s spam=%d",
				    handed, ok ? 1 : 0, guid ? guid.UTF8String : "nil", spam ? 1 : 0);
				verify_store(guid);
			};
			((void (*)(id, SEL, id, id, id))objc_msgSend)(session, process16, md, nil, done16);
		}
		say("handed to %s as received (SIM %u)", class_getName(object_getClass(session)), m.slot + 1);
	} @catch (NSException *e) {
		say("EXCEPTION %s: %s", e.name.UTF8String, e.reason.UTF8String);
	}
}

/* ---- sending: SMS-SUBMIT ----------------------------------------------------------------------------------------- */

static int
gsm7_code(unichar u, BOOL *extended)
{
	static const unichar ext_chars[] = { '\f', '^', '{', '}', '\\', '[', '~', ']', '|', 0x20ac };
	static const unsigned ext_codes[] = { 0x0a, 0x14, 0x28, 0x29, 0x2f, 0x3c, 0x3d, 0x3e, 0x40, 0x65 };

	*extended = NO;
	for (unsigned i = 0; i < gsm7_basic.length; i++) {
		if ([gsm7_basic characterAtIndex:i] == u && i != 0x1b) return (int)i;
	}
	for (unsigned i = 0; i < sizeof(ext_chars) / sizeof(ext_chars[0]); i++) {
		if (ext_chars[i] == u) {
			*extended = YES;
			return (int)ext_codes[i];
		}
	}
	return -1;
}

static NSData *
pack7(NSData *septets, unsigned fill)
{
	const uint8_t *s = septets.bytes;
	NSUInteger n = septets.length, bits = fill + 7 * n;
	NSMutableData *out = [NSMutableData dataWithLength:(bits + 7) / 8];
	uint8_t *o = out.mutableBytes;

	for (NSUInteger i = 0; i < n; i++) {
		NSUInteger bit = fill + 7 * i;

		o[bit / 8] |= (uint8_t)(s[i] << (bit % 8));
		if (bit % 8 > 1) {
			o[bit / 8 + 1] |= (uint8_t)(s[i] >> (8 - bit % 8));
		}
	}
	return out;
}

static NSData *
address_field(NSString *number)
{
	uint8_t digits[24];
	NSUInteger n = 0;
	BOOL international = NO;

	for (NSUInteger i = 0; i < number.length; i++) {
		unichar c = [number characterAtIndex:i];

		if (c == '+' && n == 0) {
			international = YES;
		} else if ((c >= '0' && c <= '9') || c == '*' || c == '#') {
			if (n == sizeof(digits)) return nil;
			digits[n++] = c == '*' ? 10 : c == '#' ? 11 : (uint8_t)(c - '0');
		} else if ((c | 32) >= 'a' && (c | 32) <= 'z') {
			return nil;
		} else if (c == '@' || c == ':' || c == ',' ||
		    (c > 127 && [[NSCharacterSet decimalDigitCharacterSet] characterIsMember:c])) {
			return nil;
		}
	}
	const uint8_t *from = digits;
	if (!international && n > 4 && digits[0] == 0 && digits[1] == 0) {
		international = YES;
		from += 2;
		n -= 2;
	}
	if (n < 3 || n > 20) return nil;
	NSMutableData *a = [NSMutableData data];
	uint8_t head[2] = { (uint8_t)n, international ? 0x91 : 0x81 };
	[a appendBytes:head length:2];
	for (NSUInteger i = 0; i < n; i += 2) {
		uint8_t b = (uint8_t)((i + 1 < n ? from[i + 1] : 15) << 4 | from[i]);
		[a appendBytes:&b length:1];
	}
	return a;
}

static NSArray<NSString *> *
encode_submit(NSString *to, NSString *text)
{
	static uint8_t reference;
	static BOOL seeded;
	NSMutableData *septets = [NSMutableData data];
	BOOL gsm = YES;

	for (NSUInteger i = 0; i < text.length && gsm; i++) {
		BOOL ext;
		int code = gsm7_code([text characterAtIndex:i], &ext);

		if (code < 0) {
			gsm = NO;
			break;
		}
		if (ext) {
			uint8_t esc = 0x1b;
			[septets appendBytes:&esc length:1];
		}
		uint8_t c = (uint8_t)code;
		[septets appendBytes:&c length:1];
	}
	NSData *ucs2 = gsm ? nil : [text dataUsingEncoding:NSUTF16BigEndianStringEncoding];
	NSUInteger single = gsm ? 160 : 140, per_part = gsm ? 153 : 134;
	NSUInteger total = gsm ? septets.length : ucs2.length;
	NSUInteger starts[256], parts = 0;
	NSData *address = address_field(to);
	NSMutableArray *out = [NSMutableArray array];

	if (address == nil || total == 0) return out;
	for (NSUInteger at = 0; at < total; parts++) {
		NSUInteger size = MIN(total <= single ? single : per_part, total - at);

		if (parts == 255) return out;
		if (at + size < total && gsm && ((const uint8_t *)septets.bytes)[at + size - 1] == 0x1b) {
			size--;
		} else if (at + size < total && !gsm && (((const uint8_t *)ucs2.bytes)[at + size - 2] & 0xfc) == 0xd8) {
			size -= 2;
		}
		starts[parts] = at;
		at += size;
	}
	starts[parts] = total;
	if (!seeded) {
		reference = (uint8_t)arc4random();
		seeded = YES;
	}
	reference++;
	for (NSUInteger p = 0; p < parts; p++) {
		NSUInteger from = starts[p], size = starts[p + 1] - from;
		NSMutableData *pdu = [NSMutableData data];
		uint8_t first = parts > 1 ? 0x41 : 0x01, mr = 0, pid = 0, dcs = gsm ? 0x00 : 0x08;

		if (p + 1 == parts) first |= 0x20;
		[pdu appendBytes:&first length:1];
		[pdu appendBytes:&mr length:1];
		[pdu appendData:address];
		[pdu appendBytes:&pid length:1];
		[pdu appendBytes:&dcs length:1];
		uint8_t udh[6] = { 5, 0, 3, reference, (uint8_t)parts, (uint8_t)(p + 1) };
		if (gsm) {
			NSData *chunk = [septets subdataWithRange:NSMakeRange(from, size)];
			uint8_t udl = (uint8_t)(size + (parts > 1 ? 7 : 0));
			[pdu appendBytes:&udl length:1];
			if (parts > 1) [pdu appendBytes:udh length:6];
			[pdu appendData:pack7(chunk, parts > 1 ? 1 : 0)];
		} else {
			uint8_t udl = (uint8_t)(size + (parts > 1 ? 6 : 0));
			[pdu appendBytes:&udl length:1];
			if (parts > 1) [pdu appendBytes:udh length:6];
			[pdu appendData:[ucs2 subdataWithRange:NSMakeRange(from, size)]];
		}
		NSMutableString *hex = [NSMutableString string];
		for (NSUInteger i = 0; i < pdu.length; i++) [hex appendFormat:@"%02x", ((const uint8_t *)pdu.bytes)[i]];
		[out addObject:hex];
	}
	return out;
}

static uint32_t
sms_count(const char *name)
{
	uint32_t value = 0;
	size_t size = sizeof(value);

	return sysctlbyname(name, &value, &size, NULL, 0) == 0 ? value : 0;
}

static BOOL
send_parts(NSArray<NSString *> *pdus)
{
	int fd = open("/dev/hakios-sms", O_WRONLY);
	NSUInteger went = 0;
	const char *why = "";

	if (fd < 0) {
		say("SEND: /dev/hakios-sms: %s", strerror(errno));
		return NO;
	}
	for (NSString *hex in pdus) {
		uint32_t sent0 = sms_count("kern.hakios.sms_sent"), failed0 = sms_count("kern.hakios.sms_send_failed");
		NSString *line = [NSString stringWithFormat:@"S %@\n", hex];
		BOOL taken = NO;

		if (write(fd, line.UTF8String, strlen(line.UTF8String)) <= 0) {
			why = strerror(errno);
			break;
		}
		why = "no answer";
		for (int waited = 0; waited < 4 * 240; waited++) {
			if (sms_count("kern.hakios.sms_sent") != sent0) { taken = YES; break; }
			if (sms_count("kern.hakios.sms_send_failed") != failed0) { why = "refused, or no word from the network"; break; }
			usleep(250000);
		}
		if (!taken) break;
		went++;
	}
	close(fd);
	say("SEND: %lu of %lu part(s) taken%s%s", (unsigned long)went, (unsigned long)pdus.count, went == pdus.count ? "" : ": ",
	    went == pdus.count ? "" : why);
	return went > 0 && went == pdus.count;
}

static NSMutableArray<NSDictionary *> *awaiting;
static NSMutableArray<NSDictionary *> *early;

static NSString *
number_tail(NSString *number)
{
	NSMutableString *digits = [NSMutableString string];

	for (NSUInteger i = 0; i < number.length; i++) {
		unichar c = [number characterAtIndex:i];
		if (c >= '0' && c <= '9') [digits appendFormat:@"%C", c];
	}
	return digits.length > 8 ? [digits substringFromIndex:digits.length - 8] : digits;
}

static BOOL
same_text(NSDictionary *a, NSDictionary *b)
{
	return [a[@"ref"] isEqual:b[@"ref"]] && [a[@"number"] isEqual:b[@"number"]];
}

static void
tell_report(NSDictionary *text, NSDictionary *report)
{
	unsigned status = [report[@"status"] unsignedIntValue];
	id session = text[@"session"];
	SEL receipt = sel_registerName("didReceiveMessageDeliveryReceiptForMessageID:date:");

	if (status >= 0x20 || ![session respondsToSelector:receipt]) {
		say("REPORT: reference %u, status %#x: %s", [report[@"ref"] unsignedIntValue], status, status < 0x20 ?
		    "delivered, but the session cannot be told" : status < 0x40 ? "not yet, the message centre keeps trying" : "NOT DELIVERED");
		return;
	}
	@try {
		BOOL ok = ((BOOL (*)(id, SEL, id, id))objc_msgSend)(session, receipt, text[@"guid"], [NSDate date]);

		say("REPORT: reference %u: DELIVERED to the other phone (the session was told: %s)", [report[@"ref"] unsignedIntValue],
		    ok ? "yes" : "no");
	} @catch (NSException *e) {
		say("REPORT: delivered, not told: %s", e.reason.UTF8String);
	}
}

static void
note_sent(id session, id guid, NSString *to, uint32_t ref)
{
	if (guid == nil || session == nil) return;
	NSDictionary *text = @{ @"ref": @(ref & 0xff), @"number": number_tail(to), @"guid": guid, @"session": session };

	for (NSDictionary *report in early) {
		if (same_text(text, report)) {
			tell_report(text, report);
			if ([report[@"status"] unsignedIntValue] >= 0x20) break;
			[early removeObject:report];
			return;
		}
	}
	if (awaiting == nil) awaiting = [NSMutableArray array];
	if (awaiting.count >= 50) [awaiting removeObjectAtIndex:0];
	[awaiting addObject:text];
}

static BOOL
status_report(NSData *pdu)
{
	const uint8_t *p = pdu.bytes;
	size_t bytes;

	if (pdu.length < 19 || (p[0] & 3) != 2) return NO;
	bytes = (p[2] + 1u) / 2;
	if (4 + bytes + 14 >= pdu.length) return NO;
	NSDictionary *report = @{ @"ref": @(p[1]), @"number": number_tail(semi_octets(p + 4, bytes, p[2])),
		                  @"status": @(p[4 + bytes + 14]) };
	for (NSDictionary *text in awaiting) {
		if (same_text(text, report)) {
			tell_report(text, report);
			if (p[4 + bytes + 14] < 0x20) [awaiting removeObject:text];
			return YES;
		}
	}
	say("REPORT: reference %u, status %#x, for no text known here (yet)", p[1], p[4 + bytes + 14]);
	if (early == nil) early = [NSMutableArray array];
	if (early.count >= 20) [early removeObjectAtIndex:0];
	[early addObject:report];
	return YES;
}

static NSString *
chat_number(id chat)
{
	id v = [chat isKindOfClass:[NSString class]] ? chat : (get(chat, "chatIdentifier") ?: get(chat, "identifier"));
	return [v isKindOfClass:[NSString class]] ? [v componentsSeparatedByString:@";"].lastObject : nil;
}

static IMP orig_send3, orig_send4;

static void
tell_session(id self, id message, id chat, unsigned char style, BOOL went)
{
	SEL did = sel_registerName("didSendMessage:forChat:style:"), set = sel_registerName("setErrorCode:");
	SEL error = sel_registerName("didReceiveError:forMessageID:forceError:");
	id guid = get(message, "guid");

	@try {
		if ([self respondsToSelector:did] && (went || [message respondsToSelector:set])) {
			if ([message respondsToSelector:set]) {
				((void (*)(id, SEL, unsigned int))objc_msgSend)(message, set, went ? 0 : 4);
			}
			((void (*)(id, SEL, id, id, unsigned char))objc_msgSend)(self, did, message, chat, style);
			say("SEND: %s", went ? "THE NETWORK TOOK IT -- the session was told it went" :
			    "FAILED -- the message got error 4 and was handed back (Not Delivered)");
		} else if (!went && guid != nil && [self respondsToSelector:error]) {
			((void (*)(id, SEL, unsigned int, id, BOOL))objc_msgSend)(self, error, 4, guid, YES);
			say("SEND: FAILED -- no setErrorCode: on %s: told by didReceiveError instead", object_getClassName(message));
		} else {
			say("SEND: %s, and the session could not be told", went ? "went" : "failed");
		}
	} @catch (NSException *e) {
		say("SEND: %s, not told: %s", went ? "went" : "failed", e.reason.UTF8String);
	}
}

static BOOL
our_send(id self, id message, id chat, unsigned char style)
{
	NSString *text = get(message, "plainBody");
	NSString *to = chat_number(chat);

	if (text == nil) {
		id body = get(message, "body");
		text = [body isKindOfClass:[NSAttributedString class]] ? [(NSAttributedString *)body string] : nil;
	}
	BOOL attachment = [text rangeOfString:@"\uFFFC"].location != NSNotFound;
	text = [text stringByReplacingOccurrencesOfString:@"\uFFFC" withString:@""];
	NSData *address = address_field(to);
	say("SEND (Messages) style %c, %lu characters%s, to %s (%u digits, type %#x)", style, (unsigned long)text.length,
	    attachment ? " and an attachment" : "", address ? "a number" : to.length ? "NO NUMBER" : "?",
	    address ? ((const uint8_t *)address.bytes)[0] : 0, address ? ((const uint8_t *)address.bytes)[1] : 0);
	if (text.length == 0 && !attachment) {
		return NO;
	}
	if (style != '-' || attachment || address == nil) {
		say("SEND: not possible as a text (%s)", style != '-' ? "a group" : attachment ? "an attachment" : "no number");
		dispatch_async(dispatch_get_main_queue(), ^{ tell_session(self, message, chat, style, NO); });
		return YES;
	}
	static dispatch_queue_t queue;
	static dispatch_once_t once;
	dispatch_once(&once, ^{ queue = dispatch_queue_create("hakios-sms.send", DISPATCH_QUEUE_SERIAL); });

	dispatch_async(queue, ^{
		BOOL went = send_parts(encode_submit(to, text));
		uint32_t ref = sms_count("kern.hakios.sms_reference");

		dispatch_async(dispatch_get_main_queue(), ^{
			tell_session(self, message, chat, style, went);
			if (went) note_sent(self, get(message, "guid"), to, ref);
		});
	});
	return YES;
}

static void
my_send3(id self, SEL cmd, id message, id chat, unsigned char style)
{
	if (!our_send(self, message, chat, style)) {
		((void (*)(id, SEL, id, id, unsigned char))orig_send3)(self, cmd, message, chat, style);
	}
}

static void
my_send4(id self, SEL cmd, id message, id chat, unsigned char style, id account)
{
	if (!our_send(self, message, chat, style)) {
		((void (*)(id, SEL, id, id, unsigned char, id))orig_send4)(self, cmd, message, chat, style, account);
	}
}

static IMP orig_send_id4, orig_send_id5, orig_send_item, orig_process, orig_make_sender;
static IMP orig_proc_sms_msg;

static void
my_send_id4(id self, SEL cmd, id message, id chatID, id identifier, unsigned char style)
{
	say("way in: sendMessage:toChatID:identifier:style:");
	if (!our_send(self, message, identifier ?: chatID, style)) {
		((void (*)(id, SEL, id, id, id, unsigned char))orig_send_id4)(self, cmd, message, chatID, identifier, style);
	}
}

static void
my_send_id5(id self, SEL cmd, id message, id chatID, id identifier, unsigned char style, id account)
{
	say("way in: sendMessage:toChatID:identifier:style:account:");
	if (!our_send(self, message, identifier ?: chatID, style)) {
		((void (*)(id, SEL, id, id, id, unsigned char, id))orig_send_id5)(self, cmd, message, chatID, identifier, style,
		                                                                  account);
	}
}

static void
my_send_item(id self, SEL cmd, id item, id forChat, id chat, unsigned char style)
{
	say("way in: sendMessageFromIMMessageItem:forChat:chat:style: (%s, %s)", forChat ? object_getClassName(forChat) : "nil",
	    chat ? object_getClassName(chat) : "nil");
	if (!our_send(self, item, chat_number(forChat) ? forChat : chat, style)) {
		((void (*)(id, SEL, id, id, id, unsigned char))orig_send_item)(self, cmd, item, forChat, chat, style);
	}
}

static void
my_process(id self, SEL cmd, id message, id chat, unsigned char style, BOOL watchdog, id block)
{
	say("traced: processMessageForSending:toChat:style:allowWatchdog:completionBlock: (%s, chat %s, style %c) -- NOT ours",
	    message ? object_getClassName(message) : "nil", chat ? object_getClassName(chat) : "nil", style);
	((void (*)(id, SEL, id, id, unsigned char, BOOL, id))orig_process)(self, cmd, message, chat, style, watchdog, block);
}

static id
my_make_sender(id self, SEL cmd, id item, id chat, unsigned char style, id recipients)
{
	id sender = ((id (*)(id, SEL, id, id, unsigned char, id))orig_make_sender)(self, cmd, item, chat, style, recipients);

	say("traced: makeSenderFor:forChat:chatStyle:recipients: -> %s -- NOT ours", sender ? object_getClassName(sender) : "nil");
	return sender;
}

static BOOL
my_ret_no(id self, SEL _cmd)
{
	return NO;
}

static void
my_categorize_sms(id self, SEL _cmd, id msg, id guid, id sender, BOOL relayed, id chatId, id participants,
    BOOL *checkingForSpam, id receiverCC, id body, id foundChat, id service, BOOL containsOTP, id ftGuids,
    void (^completion)(long, long, id, id, long, id, BOOL))
{
	say("traced: categorizeIncomingSMSMessage bypassed -> direct deliver (guid=%s sender=%s)",
	    guid ? [[guid description] UTF8String] : "nil",
	    sender ? [[sender description] UTF8String] : "nil");
	if (checkingForSpam != NULL) *checkingForSpam = NO;
	if (completion != nil) {
		completion(0, 0, nil, nil, 0, nil, NO);
	}
}

static void
my_proc_sms_msg(id self, SEL cmd, id smsMsg, id storageCtx, BOOL viaRelay, id svcName, id comp)
{
	id sender = get(smsMsg, "sender");
	id cc = get(smsMsg, "countryCode");
	id items = get(smsMsg, "items");
	say("traced: _processReceivedSMSMessage: cls=%s sender=%s cc=%s items=%lu svc=%s",
	    smsMsg ? object_getClassName(smsMsg) : "nil",
	    sender ? [[sender description] UTF8String] : "nil",
	    cc ? [[cc description] UTF8String] : "nil",
	    (unsigned long)([items respondsToSelector:@selector(count)] ? [items count] : 0),
	    svcName ? [[svcName description] UTF8String] : "nil");
	((void (*)(id, SEL, id, id, BOOL, id, id))orig_proc_sms_msg)(self, cmd, smsMsg, storageCtx, viaRelay, svcName, comp);
}

static BOOL
replace(Class cls, const char *name, IMP mine, IMP *orig)
{
	SEL sel = sel_registerName(name);
	Method m = cls != Nil ? class_getInstanceMethod(cls, sel) : NULL;

	if (m == NULL) {
		return NO;
	}
	*orig = method_getImplementation(m);
	if (!class_addMethod(cls, sel, mine, method_getTypeEncoding(m))) {
		method_setImplementation(class_getInstanceMethod(cls, sel), mine);
	}
	return YES;
}

/* ---- /dev/hakios-sms --------------------------------------------------------------------------------------------- */

static int sms_fd = -1;
static NSMutableData *carry;

static void
poll_device(void)
{
	char buffer[4096];
	ssize_t n;

	if (sms_fd < 0) {
		static BOOL told;

		sms_fd = open("/dev/hakios-sms", O_RDONLY | O_NONBLOCK);
		if (sms_fd < 0) {
			if (!told) say("/dev/hakios-sms cannot be opened: %s", strerror(errno));
			told = YES;
			return;
		}
		say("/dev/hakios-sms open: texts are received (dual-SIM)");
	}
	while ((n = read(sms_fd, buffer, sizeof(buffer))) > 0) {
		[carry appendBytes:buffer length:(NSUInteger)n];
	}
	for (;;) {
		const char *bytes = carry.bytes;
		const char *nl = memchr(bytes, '\n', carry.length);
		if (nl == NULL) break;
		NSString *line = [[NSString alloc] initWithBytes:bytes length:(NSUInteger)(nl - bytes) encoding:NSASCIIStringEncoding];
		[carry replaceBytesInRange:NSMakeRange(0, (NSUInteger)(nl - bytes) + 1) withBytes:NULL length:0];
		NSArray *f = [line componentsSeparatedByString:@" "];
		if (f.count < 3 || ![f[0] isEqualToString:@"R"]) continue;
		NSString *hex = f[2];
		unsigned slot = (f.count >= 4 && [f[3] isEqualToString:@"1"]) ? 1u : 0u;
		NSMutableData *pdu = [NSMutableData data];
		for (NSUInteger i = 0; i + 1 < hex.length; i += 2) {
			unsigned b = 0;
			sscanf([hex substringWithRange:NSMakeRange(i, 2)].UTF8String, "%2x", &b);
			uint8_t c = (uint8_t)b;
			[pdu appendBytes:&c length:1];
		}
		if (status_report(pdu)) continue;
		HKSMS *m = decode(pdu, slot);
		if (m == nil) {
			say("a message that is not an SMS-DELIVER, or broken (%lu bytes, SIM %u)", (unsigned long)pdu.length, slot + 1);
			continue;
		}
		if ((m = assemble(m)) != nil) {
			deliver(m);
		}
	}
}

/* ---- BlastDoor / Airlock: "am I sandboxed?" via dyld interpose --------------------------------------------------- */

extern int sandbox_check(pid_t pid, const char *operation, int type, ...) __attribute__((weak_import));

static int
my_sandbox_check(pid_t pid, const char *operation, int type, ...)
{
	const char *pn = getprogname();
	if (pn != NULL && (strstr(pn, "BlastDoor") != NULL || strstr(pn, "Airlock") != NULL) &&
	    operation == NULL && (pid == getpid() || pid == 0)) {
		return 1;
	}
	va_list ap;
	va_start(ap, type);
	void *argument = (type & 0xffff) != 0 ? va_arg(ap, void *) : NULL;
	va_end(ap);
	return (type & 0xffff) != 0 ? sandbox_check(pid, operation, type, argument) : sandbox_check(pid, operation, type);
}

__attribute__((used)) static struct { const void *replacement, *replacee; } hk_sms_interpose[] __attribute__((section("__DATA,__interpose"))) = {
	{ (const void *)my_sandbox_check, (const void *)sandbox_check },
};

static BOOL
modem_this_boot(void)
{
	char args[1024] = "";
	size_t size = sizeof(args) - 1;

	return sysctlbyname("kern.bootargs", args, &size, NULL, 0) == 0 && strstr(args, "cell=1") != NULL;
}

/* ---- MobileSMS: "Shared with You" app icons ---------------------------------------------------------------------- */

static IMP orig_lpimage_init;

static id
our_lpimage_init(id self, SEL _cmd, NSData *data, NSString *mime, id properties)
{
	if (data == nil || data.length == 0) {
		static const unsigned char png[] = {
			0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x0d, 0x49, 0x48, 0x44, 0x52, 0x00, 0x00,
			0x00, 0x01, 0x00, 0x00, 0x00, 0x01, 0x08, 0x06, 0x00, 0x00, 0x00, 0x1f, 0x15, 0xc4, 0x89, 0x00, 0x00, 0x00,
			0x0b, 0x49, 0x44, 0x41, 0x54, 0x78, 0xda, 0x63, 0x60, 0x00, 0x02, 0x00, 0x00, 0x05, 0x00, 0x01, 0xe9, 0xfa,
			0xdc, 0xd8, 0x00, 0x00, 0x00, 0x00, 0x49, 0x45, 0x4e, 0x44, 0xae, 0x42, 0x60, 0x82,
		};
		static int told;

		if (told++ < 3) say("Messages: an image without data (an app icon) -> an empty tile");
		data = [NSData dataWithBytes:png length:sizeof(png)];
		mime = @"image/png";
	}
	return ((id (*)(id, SEL, NSData *, NSString *, id))orig_lpimage_init)(self, _cmd, data, mime, properties);
}

static void
messages_app(void)
{
	dlopen("/System/Library/Frameworks/LinkPresentation.framework/LinkPresentation", RTLD_NOW);
	Class cls = objc_getClass("LPImage");

	if (cls != Nil && class_getInstanceMethod(cls, sel_registerName("initWithData:MIMEType:properties:")) != NULL) {
		replace(cls, "initWithData:MIMEType:properties:", (IMP)our_lpimage_init, &orig_lpimage_init);
		say("Messages: app icons without data are drawn empty, not a crash");
	} else {
		say("Messages: no -[LPImage initWithData:MIMEType:properties:] here");
	}
}

__attribute__((constructor))
static void
hakios_sms_init(void)
{
	static dispatch_source_t timer;
	const char *pn = getprogname();

	if (pn != NULL && strcmp(pn, "MobileSMS") == 0) {
		messages_app();
		return;
	}
	if (!modem_this_boot()) {
		return;
	}
	if (pn != NULL && (strstr(pn, "BlastDoor") != NULL || strstr(pn, "Airlock") != NULL)) {
		say("BlastDoor/Airlock told it is sandboxed (dyld interpose)");
		return;
	}
	if (pn == NULL || strcmp(pn, "imagent") != 0) {
		return;
	}
	pending = [NSMutableDictionary dictionary];
	carry = [NSMutableData data];
	timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
	dispatch_source_set_timer(timer, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC), 2 * NSEC_PER_SEC, NSEC_PER_SEC / 2);
	dispatch_source_set_event_handler(timer, ^{
		static BOOL hooked;
		static unsigned ticks;
		Class sms = objc_getClass("SMSServiceSession");

		if (!hooked && sms != Nil && ticks++ < 90) {
			BOOL a = replace(sms, "sendMessage:toChat:style:", (IMP)my_send3, &orig_send3);
			BOOL b = replace(sms, "sendMessage:toChat:style:account:", (IMP)my_send4, &orig_send4);
			BOOL c = replace(sms, "sendMessage:toChatID:identifier:style:", (IMP)my_send_id4, &orig_send_id4);
			BOOL d = replace(sms, "sendMessage:toChatID:identifier:style:account:", (IMP)my_send_id5, &orig_send_id5);
			BOOL e = replace(sms, "sendMessageFromIMMessageItem:forChat:chat:style:", (IMP)my_send_item, &orig_send_item);
			BOOL f = replace(sms, "processMessageForSending:toChat:style:allowWatchdog:completionBlock:", (IMP)my_process,
			                 &orig_process);
			BOOL g = replace(sms, "makeSenderFor:forChat:chatStyle:recipients:", (IMP)my_make_sender, &orig_make_sender);
			BOOL h = replace(sms, "_processReceivedSMSMessage:storageContext:receivedViaRelay:serviceName:completionBlock:",
			                 (IMP)my_proc_sms_msg, &orig_proc_sms_msg);

			Class fc = objc_getClass("IMDFilteringController");
			IMP dummy = NULL;
			BOOL fc1 = NO, fc2 = NO, fc3 = NO, fc4 = NO;
			if (fc != Nil) {
				fc1 = replace(fc, "_isSpamFilteringEnabled", (IMP)my_ret_no, &dummy);
				fc2 = replace(fc, "isFilterUnknownSendersEnabled", (IMP)my_ret_no, &dummy);
				fc3 = replace(fc, "isJunkFilteringEnabled", (IMP)my_ret_no, &dummy);
				fc4 = replace(fc, "categorizeIncomingSMSMessage:messageGUID:sender:wasRelayed:chatIdentifier:participants:checkingForSpam:myReceiverISOCountryCode:messageBody:foundChat:service:containsOneTimeCode:fileTransferGUIDs:completion:",
				              (IMP)my_categorize_sms, &dummy);
			}

			hooked = a || b || c || d || e;
			say("sending through the kernel: sendMessage:toChat:style: %s, ...account: %s, toChatID:identifier: %s/%s, "
			    "FromIMMessageItem: %s; traced: processMessageForSending %s, makeSenderFor %s, procSMSMsg %s; filterBypass=%d%d%d%d",
			    a ? "taken" : "-", b ? "taken" : "-", c ? "taken" : "-", d ? "taken" : "-", e ? "taken" : "-",
			    f ? "yes" : "-", g ? "yes" : "-", h ? "yes" : "-", fc1, fc2, fc3, fc4);
		}
		poll_device();
	});
	dispatch_resume(timer);
	say("built in (libhakios-sms d81): dual-SIM texts from and to the modem");
}
