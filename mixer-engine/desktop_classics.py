# SPDX-License-Identifier: GPL-2.0-only
"""Cold mono and paired profiles for the Twin desktop owner.

The board answers for a family. Pin the exact startup transcript and
control bank separately for each member. Only data generated from an
owner's installation is read here. The mapper runs outside the service.
"""
import hashlib
import json
import struct
from typing import NamedTuple


class Profile(NamedTuple):
    code: int
    render_id: int
    startup: str
    controls: str

    @property
    def board_id(self):
        # Only the pinned class and descriptor pairs compiled against the
        # Mix Rack registry use its board key. Never rewrite a directory ID.
        if (self.code, self.render_id) in (
                (129, 2062), (130, 2063), (131, 2063), (132, 2061),
                (133, 2062), (134, 2063), (135, 2063), (136, 2061)):
            return 2064
        return self.render_id


class Paired(NamedTuple):
    KEY: str
    PROFILES: tuple[Profile, Profile]
    PAIRS = ((24, 25), (26, 27))

    @property
    def CODE(self):
        return self.PROFILES[0].code

    def _profile(self, pair):
        if type(pair) is not int or pair not in (0, 1):
            raise ValueError("expected Virtual pair 0 or 1")
        return self.PROFILES[pair]

    def startup(self, pair, data):
        from classic_table import stereo_pair

        profile = self._profile(pair)
        if hashlib.sha256(data).hexdigest() != profile.startup:
            raise ValueError(f"{self.KEY} stereo startup digest mismatch")
        calls = json.loads(data)
        if stereo_pair(calls, profile.render_id) != self.PAIRS[pair]:
            raise ValueError(f"{self.KEY} stereo route differs")
        return calls

    def files(self, pair, data):
        recipe = self.startup(pair, data)[0][1]
        profile = self.PROFILES[pair]
        return {"startup.json": profile.startup, "controls.bin": profile.controls,
                **{sha + ".bill": sha for sha in recipe["resources"][5:]}}


# UAD 12.0.0.602, 48 kHz, Virtual 1. Provision individually for hardware
# validation. Inclusion here alone neither installs nor activates an effect.
PROFILES = {
    "pchannel": Profile(129, 2062,
                "a660556df9dd700ed015ffef8cdfb4be8f696c71e5d841b8b9ab72646eaee716",
                "33ad67d73af70e75595c4cb1f1922f5eae0d41611c99c9b6bc7a453840848f8e"),
    "pdelayl": Profile(131, 2063,
                "c504d6dae095eff18735c96c50160041a13f11de1fe0dbb87344eebcccd0f98a",
                "1f59b59920a881a4d80089ce2673cbddd10eef841bdc56d91ad59ac8a63eade3"),
    "pdelay": Profile(130, 2063,
                "9e1d0f1edcf407c0618838f5b4b6d1b03faa9e1a163c0fa93022127be98bfd89",
                "b268e2f0b20276a09dab1a1380884edf0da51dfc677ba940a870d8f01aff9384"),
    "preflect": Profile(132, 2061,
                "77b2ca1e79dd2400a99ff83082240e2b39cc31ce15f598ee59e2cfeae5d00b90",
                "6ac2c648e0e7b64d058971d1ae5adf1ffd94cda43afd684b212e95f73218513b"),
    "la2a": Profile(1, 2075,
                    "ee53261b459a33af4843603ef62fad969ab0dac5f1589dd27f41e39d36c05100",
                    "07cf7345de4e86ab855939cd6838c2965176923fbbd7846194695d29ef5a7841"),
    "gray": Profile(2, 2130,
                    "505298f4d8ad4b63e1e1a9e6dc536572a26d2585ac661204c886af679c685c02",
                    "5fb3a266c3fc007f59cd498a8bcfa65be25471e61c95a3766893a2ea545f79bc"),
    "silver": Profile(3, 2130,
                      "8a4aac98cbed20adb2d18ebb93a43106e27735f45ad9cc48732b25308efd3ae3",
                      "9abd42481a66ce6df353d525f402652548eee2877e131719d3766e5de95adc06"),
    "la2": Profile(4, 2130,
                   "1b3aaf863604a8637dc6d544722685be32fe504ea356b34fb3901b34c9dbff73",
                   "7fd7c965f31e227abb6b7fd00ad11c76772b69fd9530740e36dda1c45ea4ced6"),
    "1176se": Profile(5, 2070,
                      "222b4cc68b960d610fbc150a9186c26a59b35c68488c5042866fa5d2263f50ab",
                      "a3416c4acbd0b64256855e5e4a747792a040029610de5b94bfc960344ea8f26d"),
    "reva": Profile(6, 2120,
                    "5238f1dc593085c5d623527c1df6840750736e2fd951db67aac5091a210cce77",
                    "37b850aa17091190a913e1fe8656ce8b8fcc9dff92d29d60406c44c4bec6d2fb"),
    "ae": Profile(7, 2120,
                  "6a1d8102bcc9307d427d1cc847614b8a368806e47f41a10379fc7f14566cf57e",
                  "239ef147086dceeaa354601a2517b1e33a7583a13fe11fbb7b81590a588b8ada"),
    "reve": Profile(8, 2120,
                    "f13e4c5ed1364e6db5e2e3bef461a2c1088b9fd47490027c03c8d45bd3627a1a",
                    "449ca808d62dbbf9c4f55f5524af3e752417f1cd22e22658f3e21d4da6ec1ffe"),
    "bx20": Profile(9, 2181,
                    "6e919854414c5322f4e8a1323ff259c095900ba53fd938814a18edb235b28ee5",
                    "a997fa2b87d92ace560959f6ce34241e73f109e35c7768fc1f5cf78028642e2a"),
    "eqp": Profile(10, 2067,
                   "8e4306269eeda9c1c50a93bc07a8d816a884c0ef1db4b84d928119af57e79f9c",
                   "2c678a4717a34e61297f31d469cad5dd64b9e0a3a249f7b75b845b26531eced7"),
    "cs1": Profile(28, 2064,
                   "7d026667a24f8bc4393ad9e097403f9559be942e4423b653238a4505104a8878",
                   "cc41c1be69acca03ae72051331834c16de0cbd46aff29fec28572a59f7da9cd0"),
    "ampeg": Profile(38, 2248,
                     "db39588e05b8160f99f60df8ac3fd939482b559b819e50139b8ca9ef3dcd5e0a",
                     "76a46646900b248ee4ce8a54d077ea3df543e23205857b5f57cc23911394a4f2"),
    "realverb": Profile(37, 2066,
                        "882730ccd85af7cf0c4507a263c8440968c0839043dba18030f1734b61576f5f",
                        "c8fda413f3836c2abae18470589ddfdc546d0d5fedec94a241432559131401e4"),
    "maag": Profile(21, 2153,
                    "581ea715322294d6bed667018e9cf3079e68c1c51eddf6e1777d30a8b2bf9e18",
                    "c53a8ab10deededdb836bc71737f69e48e3abbaa01e72b655fd3a6cd2efb2374"),
    "helios": Profile(22, 2077,
                      "a19b1c1ab8c0960c8d173c6de8d64e24d7fe08e2268e8eca3134cbfdf0bb55bf",
                      "77d4a99c69d3ce14ffa82539dd4eb91e327fc6690e16a9b7bee7c16ca53d8cb6"),
    "pultecpro": Profile(23, 2076,
                         "bbe00430970e05d06935197208471f57ad8a4900d7c5dcc7dc9fafdf047a6269",
                         "2ddb49e42226fe80830c5d06fe0c9a73069dcf25d5ba4173783fdb78a2e9daa1"),
    "ua610b": Profile(24, 2122,
                      "5b5822cf93f5bf6ad9c59981ee5b09749372cbdb0d8e5e32b328b4cfd7e1bd1d",
                      "233f2e277cc90f1fbf96f80adf3c0da429319cf5ce175d6901a94a77384fd3cf"),
    "inflator": Profile(33, 2121,
                        "02ee972ff8fb1c6b34cf6d4c3e18df467799fe9ca3d0ac7f1fa58599993c11c8",
                        "2a609a3e2c3db6826482930364a6ae3111415b60cc79a9faa80ac8675c63cc1e"),
    "envolution": Profile(34, 2204,
                          "3e76048b0cc851d5684c8be36ea89c53621d99f8fb3689a71fe95bb0176a0d0b",
                          "529e23326fa76586b2fdcf1144ee2a2b2a1562a3c6603c8a26886c9168801ac0"),
    "raw": Profile(35, 2169,
                   "e382fd2964015ff2caa8c894329608eebeaeabc912b06505164f061375e5afc8",
                   "ee3dee48141373ef1e7d134486e70eff49a214d98d3f893109ff155f573f7028"),
    "subsynth": Profile(36, 2226,
                        "d2e41f2d8a8c3887201772964f43d1819ecb71f5eaf46aaf83ef81e6e74b65d2",
                        "287fb3f4db9402288bb28fb45c076d0d4c7d7d3bc8a461f4feb08eb3bcff60cd"),
    "moog": Profile(25, 2091,
                    "509f88f0b4db504574539177370597b320fff130ec982bfe67eef55c53470080",
                    "121f2bac699de58f43b1cf00eb1309ebe4a870346c7f20b92c9704915e96a55f"),
    "moogse": Profile(26, 2091,
                      "10f8846f732b5dbace0e23987423a8f2930c6030d0035c1ae7090a2cc2491c40",
                      "64213d8ac2e99814208a4bc0df7277aa5ce940edcb43cbc4ccf07af79d593fe3"),
    "moogxl": Profile(27, 2222,
                      "a49df3551ec7fa72d2d5dacdf431795040279ce0451da2d35bbbd623692270cf",
                      "7504560795e2dfac98ace6cbb44f4d3ae589e8f3486d57dac7d25ace4a1c5e68"),
    "neve88legacy": Profile(15, 2080,
                            "46adf085c9c84b5de89a532bd5cc1313940352bc9f7c17c162153ecb637bfe93",
                            "bb8f74e22bcb625bd881e9daf4f5be082b8f647b7e77b33723305e66e052d568"),
    "neve88": Profile(16, 2190,
                      "addb34b02e8c1452bb7f780bc1c962ea2d02565e0e07e6bd4ee269c459e76afd",
                      "283a2ef3751108864e60632eef02c0c84c7fbf438124077d5923ea753708fc7e"),
}

# Live-only recipes for the four-lane transport. Never accept these as a
# fixed cold-session insert on older installations.
NEVE88 = frozenset(("neve88legacy", "neve88"))
GRID = frozenset(("pchannel", "pdelay", "pdelayl", "preflect",
                  "maag", "helios", "pultecpro", "ua610b", "inflator", "envolution", "raw", "subsynth",
                  "moog", "moogse", "moogxl", "cs1", "realverb", "ampeg"))
LIVE_ONLY = NEVE88 | GRID | {"reve"}


# The full transcript pin also covers all observations, modules and scratch.
# These separate pins are shared by the compiler and sparse offline driver.
_AMPEG_PAGES = (
    (994, "2fd627edbd84943215dc046213f882b6cd3d77628257d3633edc360532819a5c"),
    (1008, "285f92578d3f561da740305fc9d41869ca4e8543ac15dea43622307c86fd68c9"),
    (557, "4dcc3eeb0f4dbd9db0989686202097ef927ffa0fcee952e51cd6acacf0676c9c"),
)
# Stereo CREATE sets both carrier heads to 2/2. The effect head stays
# at 1/1 until the final page sets both widths and reasserts the wet tap.
_AMPEG_STEREO_PAGES = (
    (994, "04614d07f6eb14f21d63257630bd8e4f672653ebec838198b9c852944e7c18f9"),
    _AMPEG_PAGES[1],
    (562, "539a90f9470beff35ccc93813aee7d617f8bffdc193a33fa69a75ee58767bafc"),
)


def check_ampeg_page(index, words, *, stereo=False):
    pages = _AMPEG_STEREO_PAGES if stereo else _AMPEG_PAGES
    if index not in range(len(pages)):
        raise ValueError("unexpected Ampeg initializer")
    count, pin = pages[index]
    if len(words) != count or hashlib.sha256(struct.pack(f"<{count}I", *words)).hexdigest() != pin:
        raise ValueError("Ampeg initializer differs")


def check_ampeg_startup(calls, *, stereo):
    if ([call[0] for call in calls[:3]] != ["create", "write", "write"]
            or [call for call in calls[3:] if call[0] != "read"] != [["start"]]):
        raise ValueError("unexpected staged startup")
    for index, words in enumerate((calls[0][1]["commands"], calls[1][1], calls[2][1])):
        check_ampeg_page(index, words, stereo=stereo)
    if stereo and ["read", 1, 16, [200]] not in calls[3:calls.index(["start"])]:
        raise ValueError("unexpected stereo Ampeg delay")


def startup(key, data):
    profile = PROFILES[key]
    if hashlib.sha256(data).hexdigest() != profile.startup:
        raise ValueError(f"{key} startup digest mismatch")
    calls = json.loads(data)
    if calls[0][1]["render_id"] != profile.render_id:
        raise ValueError("wrong runtime descriptor")
    if key == "ampeg":
        check_ampeg_startup(calls, stereo=False)
    return calls


def files(key, data):
    # The first five modules are the already pinned and resident strips.
    recipe = startup(key, data)[0][1]
    return {"startup.json": PROFILES[key].startup, "controls.bin": PROFILES[key].controls,
            **{sha + ".bill": sha for sha in recipe["resources"][5:]}}


def load_table(key, calls, bank):
    if key == "bx20":
        from bx20_table import load_table
    elif key == "eqp":
        from eqp_table import load_table
    elif key in GRID:
        from grid_table import load_table
    elif key in NEVE88:
        from neve_table import load_table
    elif key in ("1176se", "reva", "ae", "reve"):
        from fet_table import load_table
    else:
        from classic_table import load_table
    return load_table(bank, PROFILES[key].controls, key=key, startup=calls)


def write_count(commands):
    """Count complete WRITE blocks, as ua_inst_cmd_copy does."""
    i = count = 0
    while i < len(commands):
        length = commands[i] & 0xffff
        if commands[i] >> 16 != 0x14 or not 4 <= length <= len(commands) - i:
            raise ValueError("invalid DSP write span")
        count += 1
        i += length
    return count


# Confirmed by the physical MON and REC startup transcripts. In REC the
# printed path consumes this many samples of the 200-sample carrier delay.
INPUT_LATENCY = {
    2061: 0, 2062: 0, 2063: 0,
    2054: 0, 2080: 0, 2190: 55, 2130: 56, 2153: 0, 2067: 31,
    2075: 0, 2070: 0, 2120: 55, 2077: 31, 2076: 31, 2122: 55,
    2121: 0, 2204: 22, 2169: 44, 2226: 0, 2222: 55,
}


def input_latency(recipe):
    """Moog SE and Moog share 2091 but their pinned singletons differ in size."""
    ident = recipe["render_id"]
    try:
        if ident == 2091:
            return {17: 0, 21: 55}[len(recipe["private_rows"])]
        return INPUT_LATENCY[ident]
    except KeyError:
        raise ValueError("unsupported physical title") from None


def _effect_blocks(words, base):
    """Compare every initializer in order, preserving repeated addresses and masks."""
    cursor = 0
    effect = []
    while cursor < len(words):
        length = words[cursor] & 0xffff
        if words[cursor] >> 16 != 0x14 or not 4 <= length <= len(words)-cursor:
            raise ValueError("invalid initializer")
        row, offset = divmod(words[cursor+1], 1 << 24)
        if row >= base:
            effect.append((row-base, offset, *words[cursor+2:cursor+length]))
        cursor += length
    return effect


def check_input(key, startup, physical):
    """Both transcripts are independently pinned by the owner before binding."""
    action, recipe = physical[0]
    source = startup[0][1]
    if (action != "create" or recipe["render_id"] != PROFILES[key].render_id
            or tuple(recipe["input_pair"]) not in ((0, 32), (1, 32))
            or recipe["stage"] is not True or recipe["chain"] is not True or recipe["dsp"] != 1
            or recipe.get("unison") or recipe["resources"] != source["resources"]
            or recipe["scratch"] != source["scratch"]
            or [call[0] for call in physical if call[0] != "read"] != ["create", "start"]):
        raise ValueError("unexpected mono input route")
    original = _effect_blocks(source["commands"], 6)
    moved = _effect_blocks(recipe["commands"], 10)
    if (not original or not moved or original[-1] != (0, 1, 2, 1, 1, 4)
            or moved[-1] not in ((0, 1, 2, 1, 1, 0), (0, 1, 2, 1, 1, 4))
            or moved[:-1] != original[:-1]):
        raise ValueError("input initializer differs")
    tap = moved[-1][-1]
    split = physical.index(["start"])
    latency = input_latency(recipe)
    delay = 200 - (latency if tap else 0)
    if ["read", 1, 16, [delay]] not in physical[1:split]:
        raise ValueError("unexpected input delay")
    for segment in (physical[1:split], physical[split+1:]):
        if any(["read", r, o, data] not in segment for r, o, data in (
                (0, 7, [2118]), (0, 9, [PROFILES[key].render_id]), (1, 4, [4-tap]),
                (10, 1, [1, 1]), (10, 4, [tap]))):
            raise ValueError("unconfirmed input taps or carrier")
    expected = [(r+4, o, data) for call in startup if call[0] == "read"
                for _, r, o, data in (call,) if r >= 6 and (r, o) != (6, 4)]
    actual = [(r, o, data) for call in physical if call[0] == "read"
              for _, r, o, data in (call,) if r >= 10 and (r, o) != (10, 4)]
    if actual != expected:
        raise ValueError("relocated startup observations differ")
