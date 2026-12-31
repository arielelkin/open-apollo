# SPDX-License-Identifier: GPL-2.0-only
"""Separate startup and control digests for each grid title and Virtual pair."""
from desktop_classics import Paired, Profile
import grid_table


class StereoGrid(Paired):
    def load_table(self, pair, calls, bank):
        return grid_table.load_table(bank, self._profile(pair).controls, key=self.KEY, startup=calls)


def for_key(key):
    return StereoGrid(key, _PINS[key])


_PINS = {
    "inflatorst": (
        Profile(50, 2121,
                "70807c895c75822fdc21bff48dc698e4c68d8e03b7c4006add9143326721b67b",
                "dbff27a93cedb8408e7e1e910ff4709c84499d5ae52e26b91cc0bd86bcb84835"),
        Profile(50, 2121,
                "4175ce991ede874baba235590ea7ff47681c98d61b55b0de83d997432ddd3390",
                "bff590a2d742188ce063323bcb3ff6b968a2720440cb2cdfe7db6eefd9f0ccbd"),
    ),
    "envolutionst": (
        Profile(51, 2204,
                "340d21a32633a9d0bdca8d590acd44c0054b6a654342a20057e826fa0eefe71a",
                "85905dff4a1565f5470103fa92a50b3c16db9c6d398227f969492258dcc4a925"),
        Profile(51, 2204,
                "bcf6a0c7edb4b7e361b9d0df477a24cd4afac3912dc51acb4496c577b5ece29c",
                "c62e72126ad174a36c546a0ef4d2803be5ccb4d864ea2791086f34673b114978"),
    ),
    "maagst": (
        Profile(54, 2153,
                "9c5e344b628672283c032f28570e4d7278e70ca7f2d45f5f2a7da75236c3f212",
                "bdec879d0ca23a0f2c59615bc5599e5f6a3da704d6ea7c4dc4128c2d66ce09ed"),
        Profile(54, 2153,
                "49cd6463f0d706cd2a3b850d7b9af235cd098f429a4fd22d87c838f79852a6fd",
                "b96b04d5a50bf60656855231d4a7770ed55c487ad503024e860796a178c2a0dd"),
    ),
    "heliosst": (
        Profile(56, 2077,
                "97c6033d1cc76c81c46a5239d8a9688f593f4ace00928ff559c161844c38ad88",
                "a9741f72225eab1e6ed515d3ee4cc134c7908d344930cd8ae515ccf3d359bcd6"),
        Profile(56, 2077,
                "aaecea80aafd9e38c89a64fb884fc45025a351fd8e53aa2d8c62895b47cc8859",
                "7e622dc51293ea632409c64822efeab4f2a20676f3c076352ec5179cc833d9ce"),
    ),
    "pultecprost": (
        Profile(55, 2076,
                "63167518262fa5f0f65c72d133031accd05d194c3681c07ea83929a901d5fa9b",
                "34091ba968431a99b3c2b086073ae27c139dee3d6f92434c7c6c64f9ebbfedda"),
        Profile(55, 2076,
                "779dc50f67a28cad742cdfe749305ace2919b0eb27f11e4a3bfa1bbb815a1532",
                "df40605152fbe20afb5624a325704bfb46a308fca307bccd12b6c431362f1e29"),
    ),
}
