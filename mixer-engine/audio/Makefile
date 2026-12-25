# SPDX-License-Identifier: GPL-2.0-only
CFLAGS ?= -O2 -g
PKG_CONFIG ?= pkg-config

oa-pw-duplex: duplex.c pcm.c pcm.h
	$(PKG_CONFIG) --print-errors --exists 'libpipewire-0.3 >= 0.3.68' alsa
	$(CC) $(CPPFLAGS) $(CFLAGS) -Wall -Wextra -std=gnu11 \
		$$($(PKG_CONFIG) --cflags libpipewire-0.3 alsa) duplex.c pcm.c $(LDFLAGS) \
		$$($(PKG_CONFIG) --libs libpipewire-0.3 alsa) $(LDLIBS) -o $@

.PHONY: clean
clean:
	$(RM) oa-pw-duplex
