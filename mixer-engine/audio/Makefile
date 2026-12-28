# SPDX-License-Identifier: GPL-2.0-only
CFLAGS ?= -O2 -g
PKG_CONFIG ?= pkg-config
SOURCES = duplex.c desktop.c pcm.c
HEADERS = desktop.h pcm.h

oa-pw-duplex: $(SOURCES) $(HEADERS)
test-duplex: ../tests/audio/test_duplex.c $(SOURCES) $(HEADERS)

oa-pw-duplex test-duplex:
	$(PKG_CONFIG) --print-errors --exists 'libpipewire-0.3 >= 0.3.68' alsa
	$(CC) $(CPPFLAGS) $(CFLAGS) -Wall -Wextra -std=gnu11 \
		$$($(PKG_CONFIG) --cflags libpipewire-0.3 alsa) \
		$(if $(filter test-duplex,$@),$<,$(SOURCES)) $(LDFLAGS) \
		$$($(PKG_CONFIG) --libs libpipewire-0.3 alsa) -lm $(LDLIBS) -o $@

.PHONY: clean check
check: oa-pw-duplex test-duplex
	./test-duplex

clean:
	$(RM) oa-pw-duplex test-duplex
