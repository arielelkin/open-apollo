# SPDX-License-Identifier: GPL-2.0-only
"""Compile the diagnostic probe against PCI mocks, with no DMA or BAR writes."""
import csrc


def test_identify_isolated_from_normal_probe():
    core = csrc.source('ua_core.c')
    probe = csrc.extract(core, 'static int ua_probe(')
    assert probe.index('if (identify_only)\n\t\treturn ua_identify_only(pdev);') < probe.index('kzalloc(')
    assert 'module_param(identify_only, charp, 0444)' in core
    serial = csrc.extract(core, 'static void ua_read_serial_type(')
    assert 'ua_serial_lookup(ua, !identify_only)' in serial


PREFIX = r'''
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
typedef uint16_t u16;
#define PCI_DEVICE_ID_UA_APOLLO 2
#define IORESOURCE_MEM 1
#define PCI_COMMAND 4
#define PCI_COMMAND_MASTER 4
#define PCI_COMMAND_MEMORY 2
#define UA_REG_OUT_NAMES_BASE 0xc2c4
#define UA_IO_DESC_WORDS 72
#define UA_REG_FPGA_REV 0x2218
#define DRIVER_NAME "test"
#define kvzalloc(n, flags) calloc(1, n)
#define kvfree free
#define dev_info(...) ((void)0)
#define dev_warn(...) ((void)0)
struct pci_dev { int device, subsystem_device; };
struct ua_device {
	struct pci_dev *pdev;
	unsigned subsystem_id, fpga_rev, fw_v2;
	void *regs;
};
static const char *identify_only = "0000:0b:00.0";
static const char *address;
static unsigned size = 65536;
static int enabled, region, mapped, seen, attempts, fail;
static u16 command;
#define pci_name(p) address
#define pci_resource_len(p, n) size
#define pci_resource_flags(p, n) IORESOURCE_MEM
#define pci_is_enabled(p) enabled
#define pci_read_config_word(p, n, v) (*(v) = command, 0)
#define pci_write_config_word(p, n, v) (command = (v), 0)
static int pci_enable_device_mem(struct pci_dev *p)
{
	assert(p && !enabled);
	attempts++;
	if (fail == 1) return -EIO;
	enabled = 1;
	command |= PCI_COMMAND_MEMORY;
	return 0;
}
#define pci_request_region(p, n, name) (fail == 2 ? -EBUSY : (region = 1, 0))
#define pci_iomap(p, n, len) (fail == 3 ? NULL : (mapped = 1, (void *)p))
#define ua_read(u, n) (assert(mapped && region && enabled), 0x90000000u)
#define ua_detect_capabilities(u) (fail == 4 ? -ENODEV : ((u)->fw_v2 = 1, 0))
#define ua_identify_io(u) (assert(mapped && region && enabled), seen++)
#define pci_iounmap(p, ptr) (assert(mapped && region && enabled), mapped = 0)
#define pci_release_region(p, n) (assert(!mapped && region && enabled), region = 0)
#define pci_disable_device(p) (assert(!mapped && !region && enabled), enabled = 0)
'''

MAIN = r'''
int main(void)
{
	struct pci_dev p = {2, 0xd};
	address = "0000:0c:00.0";
	assert(ua_identify_only(&p) == -ENODEV);
	address = identify_only;
	command = PCI_COMMAND_MASTER;
	assert(ua_identify_only(&p) == -EBUSY);
	command = 0;
	size = 0x2800;
	assert(ua_identify_only(&p) == -ENODEV);
	size = 65536;
	assert(!attempts);
	for (fail = 1; fail <= 4; fail++) {
		assert(ua_identify_only(&p) < 0);
		assert(!enabled && !mapped && !region && !command && !seen);
	}
	fail = 0;
	assert(ua_identify_only(&p) == -ENODEV);
	assert(!enabled && !mapped && !region && !command && seen == 1);
	command = PCI_COMMAND_MEMORY;
	assert(ua_identify_only(&p) == -ENODEV);
	assert(command == PCI_COMMAND_MEMORY && seen == 2);
	return 0;
}
'''


def test_identify_cleanup():
    probe = csrc.extract(csrc.source('ua_core.c'), 'static int ua_identify_only(')
    csrc.build_and_run(PREFIX + probe + MAIN)
