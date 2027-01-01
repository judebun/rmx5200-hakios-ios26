/*
 * D84 r5: Mainline Linux audioreach_alloc_graph_pkt()-exact 2-subgraph AudioReach speaker playback graph
 * for realme GT8 Pro (SM8850 / canoe, Primary MI2S -> dual TFA9865).
 *
 * Fixes over r4:
 *   1. WR_SHMEM (0x40bd) output port ID = 1 (was 0 = PORT_ID_INVALID -> AR_EFAILED status 0x1!).
 *   2. Single grouped PIDs (0x08001001, 0x08001000, 0x08001002, 0x08001003, 0x08001004) with 8-byte aligned
 *      param_size, matching mainline Linux sound/soc/qcom/qdsp6/audioreach.c byte-for-byte.
 *   3. Distinct Container IDs (0x5001, 0x5006) vs Subgraph IDs (0x4001, 0x4006).
 *   4. Multi-variant SM8850 LPASS v11 probe: tries GC/SC/legacy container caps and I2S_SINK (0x0700100A) /
 *      AUDIO_IF_SINK (0x0700117C) / TDM_SINK (0x0700100E), then sends matching APM_CMD_SET_CFG!
 */

#define D84_MOD_WR_SHMEM      0x07001000u
#define D84_MOD_PCM_CNV       0x07001003u
#define D84_MOD_PCM_DEC       0x07001005u
#define D84_MOD_I2S_SINK      0x0700100Au
#define D84_MOD_TDM_SINK      0x0700100Eu
#define D84_MOD_MFC           0x07001015u
#define D84_MOD_AUDIO_IF_SINK 0x0700117Cu

#define D84_CAP_CD            0x00000002u
#define D84_CAP_EP            0x00000003u
#define D84_CAP_SC            0x0B001000u
#define D84_CAP_GC            0x0B001001u

/* Dummy static arrays kept for sm8850_dsp.c graph_open_close() & playing.list subgraphs (0x4001, 0x4006). */
static const uint32_t adsp_spk_graph_open[1] = { 0 };
static const uint32_t adsp_spk_graph_cfg[1] = { 0 };
static const struct { uint32_t subgraph, to, at, words; } adsp_spk_graph_parts[3] = {
	{ 0x00004001u, 0x00000000u, 0, 0 },
	{ 0x00004006u, 0x00000000u, 0, 0 },
	{ 0x00004001u, 0x00004006u, 0, 0 },
};

static uint32_t adsp_d84_active_sink_mod = D84_MOD_I2S_SINK;

/* Emit one grouped APM parameter header + body words + 8-byte alignment pad.
 * aligned_sz=true matches mainline audioreach.c (param_size = ALIGN(body, 8));
 * aligned_sz=false matches Android GSL/ACDB (param_size = exact body, zero-padded to 8). */
static unsigned
d84_emit_param(uint32_t *out, unsigned at, uint32_t iid, uint32_t pid, const uint32_t *body, unsigned nwords, bool aligned_sz)
{
	unsigned body_bytes = nwords * 4u;
	unsigned pad_bytes = (body_bytes + 7u) & ~7u;
	unsigned pad_words = pad_bytes / 4u;

	out[at + 0] = iid;
	out[at + 1] = pid;
	out[at + 2] = aligned_sz ? pad_bytes : body_bytes;
	out[at + 3] = 0;
	memcpy(out + at + 4, body, body_bytes);
	if (pad_words > nwords) {
		out[at + 4 + nwords] = 0;
	}
	return at + 4u + pad_words;
}

static unsigned
d84_build_graph_open(uint32_t *buf, uint32_t cap_s, uint32_t cap_d, uint32_t pos_d, uint32_t sink_mod,
    uint32_t cont_s, uint32_t cont_d, bool aligned_sz, bool include_stream, bool include_dev)
{
	uint32_t tmp[96];
	unsigned at = 0, w;

	/* 1. APM_PARAM_ID_SUB_GRAPH_CONFIG (0x08001001) */
	w = 0;
	tmp[w++] = (include_stream ? 1u : 0u) + (include_dev ? 1u : 0u);
	if (include_stream) {
		tmp[w++] = 0x4001u; tmp[w++] = 3u;
		tmp[w++] = 0x0800100Eu; tmp[w++] = 4u; tmp[w++] = 2u; /* PERF = LOW_LATENCY */
		tmp[w++] = 0x0800100Fu; tmp[w++] = 4u; tmp[w++] = 2u; /* DIR  = RX */
		tmp[w++] = 0x08001010u; tmp[w++] = 4u; tmp[w++] = 1u; /* SID  = AUDIO_PLAYBACK */
	}
	if (include_dev) {
		tmp[w++] = 0x4006u; tmp[w++] = 3u;
		tmp[w++] = 0x0800100Eu; tmp[w++] = 4u; tmp[w++] = 2u; /* PERF = LOW_LATENCY */
		tmp[w++] = 0x0800100Fu; tmp[w++] = 4u; tmp[w++] = 1u; /* DIR  = TX */
		tmp[w++] = 0x08001010u; tmp[w++] = 4u; tmp[w++] = 1u; /* SID  = AUDIO_PLAYBACK */
	}
	at = d84_emit_param(buf, at, 1u, 0x08001001u, tmp, w, aligned_sz);

	/* 2. APM_PARAM_ID_CONTAINER_CONFIG (0x08001000) */
	w = 0;
	tmp[w++] = (include_stream ? 1u : 0u) + (include_dev ? 1u : 0u);
	if (include_stream) {
		tmp[w++] = cont_s; tmp[w++] = 4u;
		tmp[w++] = 0x08001011u; tmp[w++] = 8u; tmp[w++] = 1u; tmp[w++] = cap_s;
		tmp[w++] = 0x08001012u; tmp[w++] = 4u; tmp[w++] = 1u;      /* STREAM */
		tmp[w++] = 0x08001013u; tmp[w++] = 4u; tmp[w++] = 0x2000u; /* 8192 B stack */
		tmp[w++] = 0x08001014u; tmp[w++] = 4u; tmp[w++] = 2u;      /* ADSP */
	}
	if (include_dev) {
		tmp[w++] = cont_d; tmp[w++] = 4u;
		tmp[w++] = 0x08001011u; tmp[w++] = 8u; tmp[w++] = 1u; tmp[w++] = cap_d;
		tmp[w++] = 0x08001012u; tmp[w++] = 4u; tmp[w++] = pos_d;
		tmp[w++] = 0x08001013u; tmp[w++] = 4u; tmp[w++] = 0x2000u; /* 8192 B stack */
		tmp[w++] = 0x08001014u; tmp[w++] = 4u; tmp[w++] = 2u;      /* ADSP */
	}
	at = d84_emit_param(buf, at, 1u, 0x08001000u, tmp, w, aligned_sz);

	/* 3. APM_PARAM_ID_MODULE_LIST (0x08001002) */
	w = 0;
	tmp[w++] = (include_stream ? 1u : 0u) + (include_dev ? 1u : 0u);
	if (include_stream) {
		tmp[w++] = 0x4001u; tmp[w++] = cont_s; tmp[w++] = 3u;
		tmp[w++] = D84_MOD_WR_SHMEM; tmp[w++] = 0x40bdu;
		tmp[w++] = D84_MOD_PCM_DEC;  tmp[w++] = 0x40bfu;
		tmp[w++] = D84_MOD_PCM_CNV;  tmp[w++] = 0x40c0u;
	}
	if (include_dev) {
		tmp[w++] = 0x4006u; tmp[w++] = cont_d; tmp[w++] = 2u;
		tmp[w++] = D84_MOD_MFC;      tmp[w++] = 0x40c1u;
		tmp[w++] = sink_mod;         tmp[w++] = 0x40c2u;
	}
	at = d84_emit_param(buf, at, 1u, 0x08001002u, tmp, w, aligned_sz);

	/* 4. APM_PARAM_ID_MODULE_PROP (0x08001003) */
	w = 0;
	tmp[w++] = (include_stream ? 3u : 0u) + (include_dev ? 2u : 0u);
	if (include_stream) {
		tmp[w++] = 0x40bdu; tmp[w++] = 1u; tmp[w++] = 0x08001015u; tmp[w++] = 8u; tmp[w++] = 0u; tmp[w++] = 1u;
		tmp[w++] = 0x40bfu; tmp[w++] = 1u; tmp[w++] = 0x08001015u; tmp[w++] = 8u; tmp[w++] = 1u; tmp[w++] = 1u;
		tmp[w++] = 0x40c0u; tmp[w++] = 1u; tmp[w++] = 0x08001015u; tmp[w++] = 8u; tmp[w++] = 1u; tmp[w++] = 1u;
	}
	if (include_dev) {
		tmp[w++] = 0x40c1u; tmp[w++] = 1u; tmp[w++] = 0x08001015u; tmp[w++] = 8u; tmp[w++] = 1u; tmp[w++] = 1u;
		tmp[w++] = 0x40c2u; tmp[w++] = 1u; tmp[w++] = 0x08001015u; tmp[w++] = 8u; tmp[w++] = 1u; tmp[w++] = 0u;
	}
	at = d84_emit_param(buf, at, 1u, 0x08001003u, tmp, w, aligned_sz);

	/* 5. APM_PARAM_ID_MODULE_CONN (0x08001004) -- ALL output ports = 1, input ports = 2! */
	w = 0;
	unsigned nconn = (include_stream ? 2u : 0u) + (include_dev ? 1u : 0u) + ((include_stream && include_dev) ? 1u : 0u);
	tmp[w++] = nconn;
	if (include_stream) {
		tmp[w++] = 0x40bdu; tmp[w++] = 1u; tmp[w++] = 0x40bfu; tmp[w++] = 2u;
		tmp[w++] = 0x40bfu; tmp[w++] = 1u; tmp[w++] = 0x40c0u; tmp[w++] = 2u;
	}
	if (include_stream && include_dev) {
		tmp[w++] = 0x40c0u; tmp[w++] = 1u; tmp[w++] = 0x40c1u; tmp[w++] = 2u;
	}
	if (include_dev) {
		tmp[w++] = 0x40c1u; tmp[w++] = 1u; tmp[w++] = 0x40c2u; tmp[w++] = 2u;
	}
	at = d84_emit_param(buf, at, 1u, 0x08001004u, tmp, w, aligned_sz);

	return at * 4u;
}
