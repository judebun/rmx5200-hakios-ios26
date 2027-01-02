/*
 * D84 Read-only FAT16/FAT32 + VFAT LFN reader for GT8 Pro's UFS "bluetooth_b" (fallback "bluetooth_a") partition.
 * Reads gngperifw20.tlv, gngperinv20.bin, gngbtfw20.tlv, and auto-discovers + patches gngbtnv20.* in RAM
 * (exact bt-make-nvm.py logic: Tag 17 IBS off + 115200 baud, Tag 27 deep sleep off, append gngbcscal20.bin /
 * bt_calibration.bin tags, update 3-byte LE TLV length). Zero writes to UFS!
 */
#include <kern/kalloc.h>

extern int hakios_ufs_read_partition(const char *name, uint64_t offset, uint8_t *dst, uint64_t len, uint64_t *bytes);

static inline uint16_t btv_le16(const uint8_t *p) { return (uint16_t)p[0] | ((uint16_t)p[1] << 8); }
static inline uint32_t btv_le32(const uint8_t *p) {
	return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static char btv_lower(char c) { return (c >= 'A' && c <= 'Z') ? (char)(c + 32) : c; }

static bool
btv_eq_ci(const char *a, const char *b)
{
	while (*a != 0 && *b != 0) {
		if (btv_lower(*a++) != btv_lower(*b++)) {
			return false;
		}
	}
	return *a == 0 && *b == 0;
}

static bool
btv_starts_ci(const char *s, const char *pfx)
{
	while (*pfx != 0) {
		if (*s == 0 || btv_lower(*s++) != btv_lower(*pfx++)) {
			return false;
		}
	}
	return true;
}

static uint8_t
btv_lfn_cksum(const uint8_t sname[11])
{
	uint8_t sum = 0;
	for (int i = 0; i < 11; i++) {
		sum = (uint8_t)(((sum & 1u) << 7) + (sum >> 1) + sname[i]);
	}
	return sum;
}

struct btv_vol {
	const char *part;
	uint64_t part_bytes;
	uint32_t bps, spc, clus_bytes;
	uint64_t fat_off, fat_bytes;
	uint64_t root_off;
	uint32_t root_bytes;
	uint64_t data_off;
	uint32_t max_clus, root_clus;
	bool is_fat32;
	uint8_t fat_bits;
	uint8_t fat_win[4096];
	uint64_t fat_win_off;
	bool fat_win_valid;
	uint8_t bpb[512];
};

static bool
btv_mount(struct btv_vol *v, const char *part)
{
	uint64_t pbytes = 0;

	bzero(v, sizeof(*v));
	v->part = part;
	if (hakios_ufs_read_partition(part, 0, v->bpb, sizeof(v->bpb), &pbytes) != 0 || pbytes < 4096) {
		return false;
	}
	const uint8_t *bpb = v->bpb;
	if (bpb[510] != 0x55 || bpb[511] != 0xaa) {
		return false;
	}
	uint32_t bps = btv_le16(bpb + 11);
	uint32_t spc = bpb[13];
	uint32_t rsvd = btv_le16(bpb + 14);
	uint32_t nfats = bpb[16];
	uint32_t root_cnt = btv_le16(bpb + 17);
	uint32_t tot16 = btv_le16(bpb + 19);
	uint32_t fat16 = btv_le16(bpb + 22);
	uint32_t tot32 = btv_le32(bpb + 32);
	uint32_t fat32 = btv_le32(bpb + 36);
	uint32_t tot = tot16 != 0 ? tot16 : tot32;
	uint32_t fatsz = fat16 != 0 ? fat16 : fat32;

	if ((bps != 512 && bps != 1024 && bps != 2048 && bps != 4096) || spc == 0 || (spc & (spc - 1)) != 0 ||
	    nfats == 0 || fatsz == 0 || tot <= rsvd) {
		return false;
	}
	uint32_t root_secs = (root_cnt * 32u + bps - 1u) / bps;
	uint32_t first_data = rsvd + nfats * fatsz + root_secs;
	if (first_data >= tot) {
		return false;
	}
	uint32_t data_secs = tot - first_data;
	uint32_t nclus = data_secs / spc;
	bool is32 = (fat16 == 0 && root_cnt == 0) || (nclus >= 65525u);

	v->part_bytes = pbytes;
	v->bps = bps;
	v->spc = spc;
	v->clus_bytes = bps * spc;
	v->fat_off = (uint64_t)rsvd * bps;
	v->fat_bytes = (uint64_t)fatsz * bps;
	v->root_off = (uint64_t)(rsvd + nfats * fatsz) * bps;
	v->root_bytes = root_secs * bps;
	v->data_off = (uint64_t)first_data * bps;
	v->max_clus = nclus + 2u;
	v->is_fat32 = is32;
	v->fat_bits = is32 ? 32u : (nclus < 4085u ? 12u : 16u);
	v->root_clus = is32 ? (btv_le32(bpb + 44) & 0x0fffffffu) : 0u;
	return v->clus_bytes <= (1u << 20);
}

static bool
btv_fat_byte(struct btv_vol *v, uint64_t off, uint8_t *out)
{
	if (off >= v->fat_bytes) {
		return false;
	}
	uint64_t page = off & ~4095ull;
	if (!v->fat_win_valid || v->fat_win_off != page) {
		uint64_t to_read = v->fat_bytes - page;
		if (to_read > sizeof(v->fat_win)) {
			to_read = sizeof(v->fat_win);
		}
		if (hakios_ufs_read_partition(v->part, v->fat_off + page, v->fat_win, to_read, NULL) != 0) {
			v->fat_win_valid = false;
			return false;
		}
		v->fat_win_off = page;
		v->fat_win_valid = true;
	}
	*out = v->fat_win[(uint32_t)(off - page)];
	return true;
}

static uint32_t
btv_next_clus(struct btv_vol *v, uint32_t clus)
{
	if (clus < 2u || clus >= v->max_clus) {
		return 0xffffffffu;
	}
	if (v->fat_bits == 12u) {
		uint64_t off = (uint64_t)clus + ((uint64_t)clus >> 1);
		uint8_t b0 = 0, b1 = 0;
		if (!btv_fat_byte(v, off, &b0) || !btv_fat_byte(v, off + 1u, &b1)) {
			return 0xffffffffu;
		}
		uint32_t raw = (uint32_t)b0 | ((uint32_t)b1 << 8);
		uint32_t val = (clus & 1u) ? (raw >> 4) : (raw & 0xfffu);
		return (val >= 0xff8u || val < 2u) ? 0xffffffffu : val;
	}
	uint64_t off = (v->fat_bits == 32u) ? ((uint64_t)clus * 4u) : ((uint64_t)clus * 2u);
	if (off + (v->fat_bits == 32u ? 4u : 2u) > v->fat_bytes) {
		return 0xffffffffu;
	}
	uint64_t page = off & ~4095ull;
	if (!v->fat_win_valid || v->fat_win_off != page) {
		uint64_t to_read = v->fat_bytes - page;
		if (to_read > sizeof(v->fat_win)) {
			to_read = sizeof(v->fat_win);
		}
		if (hakios_ufs_read_partition(v->part, v->fat_off + page, v->fat_win, to_read, NULL) != 0) {
			v->fat_win_valid = false;
			return 0xffffffffu;
		}
		v->fat_win_off = page;
		v->fat_win_valid = true;
	}
	uint32_t in = (uint32_t)(off - page);
	if (v->fat_bits == 32u) {
		uint32_t val = btv_le32(v->fat_win + in) & 0x0fffffffu;
		return (val >= 0x0ffffff8u || val < 2u) ? 0xffffffffu : val;
	} else {
		uint32_t val = btv_le16(v->fat_win + in);
		return (val >= 0xfff8u || val < 2u) ? 0xffffffffu : val;
	}
}

struct btv_dirent {
	uint32_t first_clus;
	uint32_t size;
	uint8_t attr;
	bool found;
	char matched_name[64];
};

static void
btv_short_name(const uint8_t e[32], char out[16])
{
	int n = 0, last = 8;
	while (last > 0 && e[last - 1] == ' ') {
		last--;
	}
	for (int i = 0; i < last; i++) {
		out[n++] = (char)e[i];
	}
	int elast = 3;
	while (elast > 0 && e[8 + elast - 1] == ' ') {
		elast--;
	}
	if (elast > 0) {
		out[n++] = '.';
		for (int i = 0; i < elast; i++) {
			out[n++] = (char)e[8 + i];
		}
	}
	out[n] = 0;
}

/* mode 0: exact match target; mode 1: prefix match target (files only); mode 2: log all entries */
static bool
btv_scan_buf(const struct btv_vol *v, const uint8_t *buf, uint32_t len, const char *target, int mode, const char *dir_label,
    char lfn[260], uint8_t *lfn_sum, bool *lfn_ok, struct btv_dirent *out)
{
	for (uint32_t off = 0; off + 32u <= len; off += 32u) {
		const uint8_t *e = buf + off;
		if (e[0] == 0x00) {
			return true;
		}
		if (e[0] == 0xe5) {
			*lfn_ok = false;
			continue;
		}
		if (e[11] == 0x0f) {
			uint8_t seq = e[0];
			uint8_t idx = seq & 0x3fu;
			if (idx == 0 || idx > 20) {
				*lfn_ok = false;
				continue;
			}
			if (seq & 0x40u) {
				bzero(lfn, 260);
				*lfn_sum = e[13];
				*lfn_ok = true;
			} else if (!*lfn_ok || e[13] != *lfn_sum) {
				*lfn_ok = false;
				continue;
			}
			static const uint8_t pos[13] = { 1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30 };
			uint32_t base = (uint32_t)(idx - 1u) * 13u;
			for (int k = 0; k < 13 && base + (uint32_t)k < 259u; k++) {
				uint16_t ch = btv_le16(e + pos[k]);
				if (ch == 0x0000 || ch == 0xffff) {
					lfn[base + (uint32_t)k] = 0;
					break;
				}
				lfn[base + (uint32_t)k] = (ch < 128u) ? (char)ch : '?';
			}
			continue;
		}
		if ((e[11] & 0x08u) != 0) {
			*lfn_ok = false;
			continue;
		}
		char sname[16];
		btv_short_name(e, sname);
		const char *best = (*lfn_ok && btv_lfn_cksum(e) == *lfn_sum && lfn[0] != 0) ? lfn : sname;
		uint32_t fsz = btv_le32(e + 28);
		if (mode == 2) {
			hakios_say("bt-vfat: %s/%s (%s%u B)\n", dir_label, best, (e[11] & 0x10u) ? "DIR " : "", fsz);
			*lfn_ok = false;
			continue;
		}
		bool match = false;
		if (mode == 0) {
			match = btv_eq_ci(sname, target) || (*lfn_ok && btv_lfn_cksum(e) == *lfn_sum && btv_eq_ci(lfn, target));
		} else if (mode == 1 && (e[11] & 0x10u) == 0) {
			match = btv_starts_ci(best, target) || btv_starts_ci(sname, target);
		}
		*lfn_ok = false;
		if (match) {
			uint32_t hi = v->is_fat32 ? btv_le16(e + 20) : 0u;
			uint32_t lo = btv_le16(e + 26);
			out->first_clus = (hi << 16) | lo;
			out->size = fsz;
			out->attr = e[11];
			out->found = true;
			strlcpy(out->matched_name, best, sizeof(out->matched_name));
			return true;
		}
	}
	return false;
}

static bool
btv_scan_dir(struct btv_vol *v, bool fixed_root, uint32_t start_clus, const char *target, int mode,
    const char *dir_label, struct btv_dirent *out)
{
	char lfn[260];
	uint8_t lfn_sum = 0;
	bool lfn_ok = false;

	bzero(out, sizeof(*out));
	if (fixed_root) {
		uint8_t *buf = kalloc_data(4096, Z_WAITOK);
		if (buf == NULL) {
			return false;
		}
		for (uint32_t done = 0; done < v->root_bytes; done += 4096) {
			uint32_t chunk = v->root_bytes - done;
			if (chunk > 4096) {
				chunk = 4096;
			}
			if (hakios_ufs_read_partition(v->part, v->root_off + done, buf, chunk, NULL) != 0) {
				break;
			}
			if (btv_scan_buf(v, buf, chunk, target, mode, dir_label, lfn, &lfn_sum, &lfn_ok, out)) {
				break;
			}
		}
		kfree_data(buf, 4096);
		return out->found;
	}
	uint8_t *cbuf = kalloc_data(v->clus_bytes, Z_WAITOK);
	if (cbuf == NULL) {
		return false;
	}
	uint32_t clus = start_clus;
	for (uint32_t guard = 0; clus >= 2u && clus < v->max_clus && guard < 4096u; guard++) {
		uint64_t off = v->data_off + (uint64_t)(clus - 2u) * v->clus_bytes;
		if (hakios_ufs_read_partition(v->part, off, cbuf, v->clus_bytes, NULL) != 0) {
			break;
		}
		if (btv_scan_buf(v, cbuf, v->clus_bytes, target, mode, dir_label, lfn, &lfn_sum, &lfn_ok, out)) {
			break;
		}
		clus = btv_next_clus(v, clus);
	}
	kfree_data(cbuf, v->clus_bytes);
	return out->found;
}

static uint8_t *
btv_read_dirent(struct btv_vol *v, const struct btv_dirent *de, uint64_t *size_out)
{
	if (!de->found || de->size == 0 || de->size > (4u << 20)) {
		return NULL;
	}
	uint8_t *out = kalloc_data(de->size, Z_WAITOK);
	if (out == NULL) {
		return NULL;
	}
	uint32_t clus = de->first_clus;
	uint32_t left = de->size;
	uint32_t pos = 0;
	for (uint32_t guard = 0; left > 0 && clus >= 2u && clus < v->max_clus && guard < 8192u; guard++) {
		uint32_t chunk = left < v->clus_bytes ? left : v->clus_bytes;
		uint64_t off = v->data_off + (uint64_t)(clus - 2u) * v->clus_bytes;
		int rrc = hakios_ufs_read_partition(v->part, off, out + pos, chunk, NULL);
		if (rrc != 0) {
			hakios_say("bt-vfat: read %s failed rc=%d at pos=%u clus=%u off=%llu chunk=%u\n",
			    de->matched_name, rrc, pos, clus, (unsigned long long)off, chunk);
			kfree_data(out, de->size);
			return NULL;
		}
		pos += chunk;
		left -= chunk;
		if (left > 0) {
			uint32_t next = btv_next_clus(v, clus);
			if (next == 0xffffffffu) {
				hakios_say("bt-vfat: read %s chain ended early at pos=%u/%u clus=%u max=%u fat_bytes=%llu\n",
				    de->matched_name, pos, de->size, clus, v->max_clus, (unsigned long long)v->fat_bytes);
			}
			clus = next;
		}
	}
	if (left != 0) {
		hakios_say("bt-vfat: read %s incomplete left=%u/%u first_clus=%u clus=%u max=%u\n",
		    de->matched_name, left, de->size, de->first_clus, clus, v->max_clus);
		kfree_data(out, de->size);
		return NULL;
	}
	if (size_out != NULL) {
		*size_out = de->size;
	}
	return out;
}

static uint8_t *
btv_find_and_read(struct btv_vol *v, const char *name, int mode, uint64_t *size_out, char matched[64])
{
	struct btv_dirent img_dir, de;

	/* 1. Try /image/<name> first (standard Qualcomm bt_firmware layout) */
	if (btv_scan_dir(v, !v->is_fat32, v->root_clus, "image", 0, "", &img_dir) && (img_dir.attr & 0x10u) != 0) {
		if (btv_scan_dir(v, false, img_dir.first_clus, name, mode, "/image", &de)) {
			if (matched != NULL) {
				strlcpy(matched, de.matched_name, 64);
			}
			return btv_read_dirent(v, &de, size_out);
		}
	}
	/* 2. Fallback: root /<name> */
	if (btv_scan_dir(v, !v->is_fat32, v->root_clus, name, mode, "", &de)) {
		if (matched != NULL) {
			strlcpy(matched, de.matched_name, 64);
		}
		return btv_read_dirent(v, &de, size_out);
	}
	return NULL;
}

struct btv_cache_entry {
	char name[64];
	uint8_t *data;
	uint64_t size;
};
static struct btv_cache_entry btv_cache[8];
static unsigned btv_cache_count;
static bool btv_listed;
static uint8_t bt_vfat_baud_code = 0; /* 0x00=115200, 0x0a=921600 */

static uint8_t *
btv_build_patched_nvm(struct btv_vol *v, const char *req_name, uint64_t *size_out)
{
	static const char *const prefs_brh[] = { "brhbtnv20.bin", "brhbtnv20.b2e" };
	static const char *const prefs_gng[] = { "gngbtnv20.b3e", "gngbtnv20.bin" };
	bool is_brh = btv_starts_ci(req_name, "brhbtnv20.");
	const char *const *prefs = is_brh ? prefs_brh : prefs_gng;
	const char *pfx = is_brh ? "brhbtnv20." : "gngbtnv20.b";
	uint8_t *raw = NULL;
	uint64_t raw_sz = 0;
	char matched[64] = "";

	for (unsigned i = 0; i < 2 && raw == NULL; i++) {
		raw = btv_find_and_read(v, prefs[i], 0, &raw_sz, matched);
	}
	if (raw == NULL) {
		raw = btv_find_and_read(v, pfx, 1, &raw_sz, matched);
	}
	if (raw == NULL || raw_sz < 16 || !(raw[0] == 2 || (raw[0] == 4 && raw[4] == 2))) {
		hakios_say("bt-vfat: no valid type-2/4 %s* in %s (got %p sz=%llu b0=%02x)\n",
		    pfx, v->part, raw, (unsigned long long)raw_sz, raw != NULL ? raw[0] : 0u);
		if (raw != NULL) {
			kfree_data(raw, raw_sz);
		}
		return NULL;
	}
	uint32_t hdr_off = (raw[0] == 4) ? 4u : 0u;
	hakios_say("bt-vfat: patching NVM %s (%llu B, hdr=%u) from %s (IBS off, 115200 baud, deep sleep off)\n",
	    matched, (unsigned long long)raw_sz, hdr_off, v->part);

	/* Patch tags 17 & 27 in-place in raw buffer */
	uint32_t tlv_len = (uint32_t)raw[hdr_off + 1] | ((uint32_t)raw[hdr_off + 2] << 8) | ((uint32_t)raw[hdr_off + 3] << 16);
	uint32_t end = (hdr_off + 4u + tlv_len < (uint32_t)raw_sz) ? (hdr_off + 4u + tlv_len) : (uint32_t)raw_sz;
	for (uint32_t idx = hdr_off + 4u; idx + 12u <= end; ) {
		uint32_t tag = btv_le16(raw + idx);
		uint32_t tlen = btv_le16(raw + idx + 2);
		if (idx + 12u + tlen > end) {
			break;
		}
		if (tag == 17 && tlen >= 3) {
			hakios_say("bt-vfat: NVM tag 17: %02x %02x %02x -> IBS off, speed %#x\n",
			    raw[idx + 12], raw[idx + 13], raw[idx + 14], bt_vfat_baud_code);
			raw[idx + 12] &= 0x7fu;
			raw[idx + 13] = bt_vfat_baud_code;
		} else if (tag == 27 && tlen >= 1) {
			hakios_say("bt-vfat: NVM tag 27: %02x -> deep sleep off\n", raw[idx + 12]);
			raw[idx + 12] &= 0xfeu;
		}
		idx += 12u + tlen;
	}

	/* Optionally append non-tag-1 tags from gngbcscal20.bin & bt_calibration.bin (as bt-make-nvm.py).
	 * If raw had a 4-byte type-4 outer wrapper (raw[0]==4, raw[4]==2), strip those 4 bytes so bt_qca_identify() sees type-2 NVM. */
	uint64_t body_sz = raw_sz - hdr_off;
	uint64_t cap = body_sz + 16384u;
	uint8_t *out = kalloc_data(cap, Z_WAITOK);
	if (out == NULL) {
		*size_out = raw_sz;
		return raw;
	}
	memcpy(out, raw + hdr_off, body_sz);
	uint64_t cur = body_sz;
	kfree_data(raw, raw_sz);

	static const char *const cals[] = { "brhbcscal20.bin", "gngbcscal20.bin", "bt_calibration.bin" };
	for (unsigned c = 0; c < sizeof(cals) / sizeof(cals[0]); c++) {
		uint64_t csz = 0;
		uint8_t *cb = btv_find_and_read(v, cals[c], 0, &csz, NULL);
		if (cb == NULL) {
			continue;
		}
		if (csz >= 16 && cb[0] == 2) {
			uint32_t clen = (uint32_t)cb[1] | ((uint32_t)cb[2] << 8) | ((uint32_t)cb[3] << 16);
			uint32_t cend = (4u + clen < (uint32_t)csz) ? (4u + clen) : (uint32_t)csz;
			unsigned added = 0;
			for (uint32_t idx = 4; idx + 12u <= cend; ) {
				uint32_t tag = btv_le16(cb + idx);
				uint32_t tlen = btv_le16(cb + idx + 2);
				if (idx + 12u + tlen > cend) {
					break;
				}
				if (tag != 1 && cur + 12u + tlen <= cap) {
					memcpy(out + cur, cb + idx, 12u + tlen);
					cur += 12u + tlen;
					added++;
				}
				idx += 12u + tlen;
			}
			uint32_t new_len = (uint32_t)(cur - 4u);
			out[1] = (uint8_t)(new_len & 0xffu);
			out[2] = (uint8_t)((new_len >> 8) & 0xffu);
			out[3] = (uint8_t)((new_len >> 16) & 0xffu);
			hakios_say("bt-vfat: appended %u tags from %s (NVM now %llu B)\n", added, cals[c], (unsigned long long)cur);
		}
		kfree_data(cb, csz);
	}
	*size_out = cur;
	return out;
}

static const uint8_t *
bt_vfat_read(const char *name, uint64_t *size_out)
{
	if (name == NULL || *name == 0) {
		return NULL;
	}
	for (unsigned i = 0; i < btv_cache_count; i++) {
		if (btv_eq_ci(btv_cache[i].name, name)) {
			*size_out = btv_cache[i].size;
			return btv_cache[i].data;
		}
	}
	hakios_say("bt-vfat: requesting %s\n", name);
	struct btv_vol *v = kalloc_data(sizeof(*v), Z_WAITOK);
	if (v == NULL) {
		return NULL;
	}
	/* Wait up to 10 s for UFS active bluetooth_<slot> (with fallback to other slot) */
	const char *bt_first = "bluetooth_b", *bt_second = "bluetooth_a";
	{
		char mslot[8] = { 0 };
		if (PE_parse_boot_argn("mslot", mslot, sizeof(mslot)) && (mslot[0] == 'a' || mslot[0] == 'A')) {
			bt_first = "bluetooth_a";
			bt_second = "bluetooth_b";
		}
	}
	bool mounted = false;
	for (unsigned tries = 0; tries < 50 && !mounted; tries++) {
		if (btv_mount(v, bt_first) || btv_mount(v, bt_second)) {
			mounted = true;
			break;
		}
		if (tries == 0) {
			uint64_t pb = 0, pa = 0;
			int rcb = hakios_ufs_read_partition(bt_first, 0, NULL, 0, &pb);
			int rca = hakios_ufs_read_partition(bt_second, 0, NULL, 0, &pa);
			hakios_say("bt-vfat: mount retry: %s rc=%d (%llu B), %s rc=%d (%llu B)\n",
			    bt_first, rcb, (unsigned long long)pb, bt_second, rca, (unsigned long long)pa);
		}
		sleep_ms(200);
	}
	if (!mounted) {
		hakios_say("bt-vfat: failed to mount bluetooth_b/bluetooth_a from UFS\n");
		kfree_data(v, sizeof(*v));
		return NULL;
	}
	if (!btv_listed) {
		btv_listed = true;
		struct btv_dirent dummy;
		hakios_say("bt-vfat: mounted %s (%llu B, fat%u, bps=%u spc=%u clus=%uB fat_off=%llu fat_sz=%llu data_off=%llu max_c=%u)\n",
		    v->part, (unsigned long long)v->part_bytes, (unsigned)v->fat_bits, v->bps, v->spc, v->clus_bytes,
		    (unsigned long long)v->fat_off, (unsigned long long)v->fat_bytes, (unsigned long long)v->data_off, v->max_clus);
		(void)btv_scan_dir(v, !v->is_fat32, v->root_clus, "", 2, "", &dummy);
		if (btv_scan_dir(v, !v->is_fat32, v->root_clus, "image", 0, "", &dummy) && (dummy.attr & 0x10u) != 0) {
			struct btv_dirent d2;
			(void)btv_scan_dir(v, false, dummy.first_clus, "", 2, "/image", &d2);
		}
	}
	uint64_t sz = 0;
	uint8_t *data = NULL;
	if (btv_starts_ci(name, "brhbtnv20.") || btv_starts_ci(name, "gngbtnv20.")) {
		data = btv_build_patched_nvm(v, name, &sz);
	} else {
		char matched[64] = "";
		data = btv_find_and_read(v, name, 0, &sz, matched);
		if (data != NULL) {
			hakios_say("bt-vfat: loaded %s (%llu B) from %s\n", matched, (unsigned long long)sz, v->part);
		}
	}
	kfree_data(v, sizeof(*v));
	if (data != NULL && btv_cache_count < (sizeof(btv_cache) / sizeof(btv_cache[0]))) {
		strlcpy(btv_cache[btv_cache_count].name, name, sizeof(btv_cache[btv_cache_count].name));
		btv_cache[btv_cache_count].data = data;
		btv_cache[btv_cache_count].size = sz;
		btv_cache_count++;
	}
	if (data != NULL) {
		*size_out = sz;
	}
	return data;
}
