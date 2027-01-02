/*
 * D80 Read-only FAT16/FAT32 + VFAT LFN reader for GT8 Pro's UFS LUN 4 "modem_b" partition.
 * Reads /image/<name> directly via hakios_ufs_read_partition("modem_b", ...) — zero writes.
 */
#ifdef MODEM_VFAT_HOST_TEST
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
static void *vfat_alloc(size_t n) { return malloc(n); }
static void vfat_free(void *p, size_t n) { (void)n; free(p); }
extern int hakios_ufs_read_partition(const char *name, uint64_t offset, uint8_t *dst, uint64_t len, uint64_t *bytes);
#else
extern int hakios_ufs_read_partition(const char *name, uint64_t offset, uint8_t *dst, uint64_t len, uint64_t *bytes);
static void *vfat_alloc(size_t n) { return kalloc_data(n, Z_WAITOK); }
static void vfat_free(void *p, size_t n) { kfree_data(p, n); }
#endif

static inline uint16_t vfat_le16(const uint8_t *p) { return (uint16_t)p[0] | ((uint16_t)p[1] << 8); }
static inline uint32_t vfat_le32(const uint8_t *p) {
	return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static char vfat_lower(char c) { return (c >= 'A' && c <= 'Z') ? (char)(c + 32) : c; }

static bool
vfat_eq_ci(const char *a, const char *b)
{
	while (*a != 0 && *b != 0) {
		if (vfat_lower(*a++) != vfat_lower(*b++)) {
			return false;
		}
	}
	return *a == 0 && *b == 0;
}

static uint8_t
vfat_lfn_cksum(const uint8_t sname[11])
{
	uint8_t sum = 0;
	for (int i = 0; i < 11; i++) {
		sum = (uint8_t)(((sum & 1u) << 7) + (sum >> 1) + sname[i]);
	}
	return sum;
}

struct vfat_vol {
	const char *part;
	uint64_t part_bytes;
	uint32_t bps;
	uint32_t spc;
	uint32_t clus_bytes;
	uint64_t fat_off;
	uint64_t fat_bytes;
	uint64_t root_off;
	uint32_t root_bytes;
	uint64_t data_off;
	uint32_t max_clus;
	uint32_t root_clus;
	bool is_fat32;
	uint8_t fat_win[4096];
	uint64_t fat_win_off;
	bool fat_win_valid;
	uint8_t bpb[512];
};

static bool
vfat_mount(struct vfat_vol *v, const char *part)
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
	uint32_t bps = vfat_le16(bpb + 11);
	uint32_t spc = bpb[13];
	uint32_t rsvd = vfat_le16(bpb + 14);
	uint32_t nfats = bpb[16];
	uint32_t root_cnt = vfat_le16(bpb + 17);
	uint32_t tot16 = vfat_le16(bpb + 19);
	uint32_t fat16 = vfat_le16(bpb + 22);
	uint32_t tot32 = vfat_le32(bpb + 32);
	uint32_t fat32 = vfat_le32(bpb + 36);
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
	v->root_clus = is32 ? (vfat_le32(bpb + 44) & 0x0fffffffu) : 0u;
	return v->clus_bytes <= (1u << 20);
}

static uint32_t
vfat_next_clus(struct vfat_vol *v, uint32_t clus)
{
	if (clus < 2u || clus >= v->max_clus) {
		return 0xffffffffu;
	}
	uint64_t off = v->is_fat32 ? ((uint64_t)clus * 4u) : ((uint64_t)clus * 2u);
	if (off + 4u > v->fat_bytes) {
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
	if (v->is_fat32) {
		uint32_t val = vfat_le32(v->fat_win + in) & 0x0fffffffu;
		return (val >= 0x0ffffff8u || val < 2u) ? 0xffffffffu : val;
	} else {
		uint32_t val = vfat_le16(v->fat_win + in);
		return (val >= 0xfff8u || val < 2u) ? 0xffffffffu : val;
	}
}

struct vfat_dirent_out {
	uint32_t first_clus;
	uint32_t size;
	uint8_t attr;
	bool found;
};

static void
vfat_short_name(const uint8_t e[32], char out[16])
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

static bool
vfat_scan_dir_buf(const uint8_t *buf, uint32_t len, const char *target,
    char lfn[260], uint8_t *lfn_sum, bool *lfn_ok, struct vfat_dirent_out *out)
{
	for (uint32_t off = 0; off + 32u <= len; off += 32u) {
		const uint8_t *e = buf + off;
		if (e[0] == 0x00) {
			return true; /* end of directory */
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
				uint16_t ch = vfat_le16(e + pos[k]);
				if (ch == 0x0000 || ch == 0xffff) {
					lfn[base + (uint32_t)k] = 0;
					break;
				}
				lfn[base + (uint32_t)k] = (ch < 128u) ? (char)ch : '?';
			}
			continue;
		}
		if ((e[11] & 0x08u) != 0) { /* volume label */
			*lfn_ok = false;
			continue;
		}
		char sname[16];
		vfat_short_name(e, sname);
		bool match = vfat_eq_ci(sname, target);
		if (!match && *lfn_ok && vfat_lfn_cksum(e) == *lfn_sum) {
			match = vfat_eq_ci(lfn, target);
		}
		*lfn_ok = false;
		if (match) {
			uint32_t hi = vfat_le16(e + 20);
			uint32_t lo = vfat_le16(e + 26);
			out->first_clus = (hi << 16) | lo;
			out->size = vfat_le32(e + 28);
			out->attr = e[11];
			out->found = true;
			return true;
		}
	}
	return false;
}

static bool
vfat_find_in_dir(struct vfat_vol *v, bool fixed_root, uint32_t start_clus, const char *target, struct vfat_dirent_out *out)
{
	char lfn[260];
	uint8_t lfn_sum = 0;
	bool lfn_ok = false;

	bzero(out, sizeof(*out));
	if (fixed_root) {
		uint8_t *buf = vfat_alloc(4096);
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
			if (vfat_scan_dir_buf(buf, chunk, target, lfn, &lfn_sum, &lfn_ok, out)) {
				break;
			}
		}
		vfat_free(buf, 4096);
		return out->found;
	}
	uint8_t *cbuf = vfat_alloc(v->clus_bytes);
	if (cbuf == NULL) {
		return false;
	}
	uint32_t clus = start_clus;
	for (uint32_t guard = 0; clus >= 2u && clus < v->max_clus && guard < 4096u; guard++) {
		uint64_t off = v->data_off + (uint64_t)(clus - 2u) * v->clus_bytes;
		if (hakios_ufs_read_partition(v->part, off, cbuf, v->clus_bytes, NULL) != 0) {
			break;
		}
		if (vfat_scan_dir_buf(cbuf, v->clus_bytes, target, lfn, &lfn_sum, &lfn_ok, out)) {
			break;
		}
		clus = vfat_next_clus(v, clus);
	}
	vfat_free(cbuf, v->clus_bytes);
	return out->found;
}

static void
modem_vfat_pick_slots(const char **first, const char **second)
{
#ifndef MODEM_VFAT_HOST_TEST
	char mslot[8] = { 0 };
	if (PE_parse_boot_argn("mslot", mslot, sizeof(mslot)) && (mslot[0] == 'a' || mslot[0] == 'A')) {
		*first = "modem_a";
		*second = "modem_b";
		return;
	}
#endif
	*first = "modem_b";
	*second = "modem_a";
}

static bool
modem_vfat_ready(void)
{
	uint64_t bytes = 0;
	const char *first = NULL, *second = NULL;

	modem_vfat_pick_slots(&first, &second);
	if (hakios_ufs_read_partition(first, 0, NULL, 0, &bytes) == 0 && bytes >= 4096) {
		return true;
	}
	bytes = 0;
	return hakios_ufs_read_partition(second, 0, NULL, 0, &bytes) == 0 && bytes >= 4096;
}

const uint8_t *hakios_modem_vfat_read_path(const char *relpath, uint64_t *size_out);

const uint8_t *
hakios_modem_vfat_read_path(const char *relpath, uint64_t *size_out)
{
	struct vfat_vol *v;
	struct vfat_dirent_out cur;
	bool at_fixed_root;
	uint32_t dir_clus;
	const char *p = relpath;
	const char *first = NULL, *second = NULL;
	static bool logged_slot = false;

	if (relpath == NULL || *relpath == 0) {
		return NULL;
	}
	v = vfat_alloc(sizeof(*v));
	if (v == NULL) {
		return NULL;
	}
	modem_vfat_pick_slots(&first, &second);
	if (!vfat_mount(v, first) && !vfat_mount(v, second)) {
		vfat_free(v, sizeof(*v));
		return NULL;
	}
#ifndef MODEM_VFAT_HOST_TEST
	if (!logged_slot) {
		logged_slot = true;
		printf("hakios: modem VFAT mounted %s (%llu bytes)\n", v->part, (unsigned long long)v->part_bytes);
	}
#endif
	while (*p == '/') {
		p++;
	}
	at_fixed_root = !v->is_fat32;
	dir_clus = v->root_clus;
	bzero(&cur, sizeof(cur));
	while (*p != 0) {
		char seg[128];
		size_t slen = 0;

		while (p[slen] != 0 && p[slen] != '/') {
			if (slen + 1 < sizeof(seg)) {
				seg[slen] = p[slen];
			}
			slen++;
		}
		if (slen == 0 || slen >= sizeof(seg)) {
			vfat_free(v, sizeof(*v));
			return NULL;
		}
		seg[slen] = 0;
		p += slen;
		while (*p == '/') {
			p++;
		}
		if (!vfat_find_in_dir(v, at_fixed_root, dir_clus, seg, &cur)) {
			vfat_free(v, sizeof(*v));
			return NULL;
		}
		if (*p != 0) {
			if ((cur.attr & 0x10u) == 0) {
				vfat_free(v, sizeof(*v));
				return NULL;
			}
			at_fixed_root = false;
			dir_clus = cur.first_clus;
		} else if ((cur.attr & 0x10u) != 0) {
			vfat_free(v, sizeof(*v));
			return NULL;
		}
	}
	if (!cur.found || cur.size == 0 || cur.size > (64u << 20)) {
		vfat_free(v, sizeof(*v));
		return NULL;
	}
	uint8_t *buf = vfat_alloc(cur.size);
	if (buf == NULL) {
		vfat_free(v, sizeof(*v));
		return NULL;
	}
	uint32_t clus = cur.first_clus;
	uint32_t done = 0;
	while (done < cur.size) {
		if (clus < 2u || clus >= v->max_clus) {
			vfat_free(buf, cur.size);
			vfat_free(v, sizeof(*v));
			return NULL;
		}
		uint32_t run_start = clus, run_cnt = 1;
		uint32_t remain = cur.size - done;
		uint32_t max_run = (remain + v->clus_bytes - 1u) / v->clus_bytes;
		uint32_t cap_run = (1u << 20) / v->clus_bytes; /* coalesce up to 1 MiB per UFS read */
		if (cap_run == 0) {
			cap_run = 1;
		}
		if (max_run > cap_run) {
			max_run = cap_run;
		}
		uint32_t next = vfat_next_clus(v, clus);
		while (run_cnt < max_run && next == clus + 1u) {
			clus = next;
			run_cnt++;
			next = vfat_next_clus(v, clus);
		}
		uint64_t bytes_run = (uint64_t)run_cnt * v->clus_bytes;
		if (bytes_run > remain) {
			bytes_run = remain;
		}
		uint64_t disk_off = v->data_off + (uint64_t)(run_start - 2u) * v->clus_bytes;
		if (hakios_ufs_read_partition(v->part, disk_off, buf + done, bytes_run, NULL) != 0) {
			vfat_free(buf, cur.size);
			vfat_free(v, sizeof(*v));
			return NULL;
		}
		done += (uint32_t)bytes_run;
		clus = next;
	}
	vfat_free(v, sizeof(*v));
	*size_out = cur.size;
	return buf;
}

static const uint8_t *
modem_vfat_read(const char *name, uint64_t *size_out)
{
	char path[192];

	snprintf(path, sizeof(path), "image/%s", name);
	return hakios_modem_vfat_read_path(path, size_out);
}
