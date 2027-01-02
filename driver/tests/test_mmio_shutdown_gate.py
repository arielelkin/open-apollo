"""ua_read()/ua_write(): no BAR0 access once the shutdown flag is up.

driver-v2 keeps the lock-free flag test and joins every BAR0 user before
remove() returns (ioctl_sem, the service and timer stops, free_irq,
snd_card_free); BAR0 stays mapped (pcim) until then.  Codex's version put
every access under a new io_lock spinlock to drain accesses at the flag
change; that lock is not taken here (a stalled read on a dead link would
spin other CPUs with interrupts off), so this checks the flag behaviour
only.  Rewritten from the parallel Codex work (test_mmio_shutdown_gate).
"""
import csrc

PREFIX = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdbool.h>
typedef uint32_t u32;
#define unlikely(x) (x)
#define atomic_read(p) atomic_load(p)
#define READ_ONCE(v) (v)
#define atomic_set(p,v) atomic_store(p,v)
#define U32_MAX UINT32_MAX
struct ua_device { atomic_int shutdown; unsigned char *regs;
                   struct { bool dsp_service_running; } audio; };
static bool mkii_direct;
static int reads, writes;
static u32 sample = 0x1234;
static u32 ioread32(void *p) { (void)p; reads++; return sample; }
static void iowrite32(u32 v, void *p) { (void)v; (void)p; writes++; }
'''

MAIN = r'''
int main(void)
{
	unsigned char bar[0x10000];
	struct ua_device ua = { .regs = bar };

	assert(ua_read(&ua, 0x10) == 0x1234 && reads == 1);
	ua_write(&ua, 0x10, 1);
	assert(writes == 1);

	atomic_store(&ua.shutdown, 1);
	assert(ua_read(&ua, 0x10) == 0xFFFFFFFF && reads == 1);
	ua_write(&ua, 0x10, 1);
	assert(writes == 1);

	/* Before service starts, firmware is still initializing. Neither
	 * payloads nor wraparound counters establish a loss at any time. */
	atomic_store(&ua.shutdown, 0);
	sample = U32_MAX;
	assert(ua_read(&ua, UA_REG_AX_SAMPLE_POS) == U32_MAX && !ua.shutdown);
	mkii_direct = true;
	assert(ua_read(&ua, UA_REG_NOTIF_RATE_INFO) == U32_MAX && !ua.shutdown);
	ua.audio.dsp_service_running = true;
	assert(ua_read(&ua, UA_REG_MIXER_SEQ_WR) == U32_MAX && !ua.shutdown);
	assert(ua_read(&ua, UA_REG_AX_FRAME_CTR) == U32_MAX && !ua.shutdown);
	assert(ua_read(&ua, 0x10) == U32_MAX && !ua.shutdown);
	const u32 loss[] = {UA_REG_IRQ_STATUS, UA_REG_EXT_IRQ_STATUS,
		UA_REG_AX_SAMPLE_POS, UA_REG_FPGA_REV, UA_REG_NOTIF_STATUS,
		UA_REG_NOTIF_RATE_INFO, UA_REG_AX_CONTROL, UA_REG_DMA_CTRL,
		UA_DSP_BANK_LOW + UA_RING_POSITION,
		UA_DSP_BANK_LOW + UA_RING_RESP_OFFSET + UA_RING_POSITION,
		UA_DSP_BANK_LOW + UA_DSP_BANK_STRIDE + UA_RING_POSITION,
		UA_DSP_BANK_LOW + UA_DSP_BANK_STRIDE + UA_RING_RESP_OFFSET + UA_RING_POSITION};
	assert(ua_read(&ua, UA_DSP_BANK_LOW + UA_RING_WRITE_PTR) == U32_MAX && !ua.shutdown);
	assert(ua_read(&ua, UA_DSP_BANK_LOW + 2 * UA_DSP_BANK_STRIDE + UA_RING_POSITION) ==
	       U32_MAX && !ua.shutdown);
	for (unsigned i = 0; i < sizeof(loss)/sizeof(loss[0]); i++) {
		atomic_store(&ua.shutdown, 0);
		ua.audio.dsp_service_running = i >= 2;
		sample = U32_MAX;
		reads = 0;
		assert(ua_read(&ua, loss[i]) == U32_MAX && ua.shutdown);
		sample = 0x1234;
		assert(ua_read(&ua, UA_REG_AX_SAMPLE_POS) == U32_MAX && reads == 1);
		ua_write(&ua, UA_REG_IRQ_STATUS, 1);
		assert(writes == 1);
	}
	return 0;
}
'''


def accessors():
    hdr = csrc.source('ua_apollo.h')
    constants = ('UA_REG_AX_', 'UA_REG_IRQ_STATUS', 'UA_REG_EXT_IRQ_STATUS', 'UA_REG_FPGA_REV',
                 'UA_REG_NOTIF_', 'UA_NOTIF_BANK_', 'UA_REG_DMA_CTRL', 'UA_REG_MIXER_SEQ_',
                 'UA_DSP_BANK_', 'UA_RING_POSITION', 'UA_RING_RESP_OFFSET', 'UA_RING_WRITE_PTR')
    defines = '\n'.join(line for line in hdr.splitlines() if line.startswith('#define ')
                        and line.split()[1].startswith(constants))
    return '\n'.join((defines, csrc.extract(hdr, 'static inline bool ua_mkii_loss_register('),
                      csrc.extract(hdr, 'static inline u32 ua_read('),
                      csrc.extract(hdr, 'static inline void ua_write(')))


def test_flag_blocks_bar0():
    csrc.build_and_run(PREFIX + accessors() + MAIN)
