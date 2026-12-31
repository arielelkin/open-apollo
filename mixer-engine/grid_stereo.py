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
    "pchannelst": (
        Profile(133, 2062,
                "63147baec60d54ad3b513b71b2c639723c2e2a6c6a3251fcb68368d56f700ba8",
                "293871628f52a0f572eeebf359de9f67f07db9bd2c8dfe72e2d4f54088bd2e45"),
        Profile(133, 2062,
                "da33117f347b7906c7de8f62f84529e803bdc06576f5e90bf836610e47cab3b3",
                "306c0d1b799cf106775382e0832a819ffffc85f4d79e4e5f6371615d5d4052b1"),
    ),
    "pdelaylst": (
        Profile(135, 2063,
                "4f70103b25b2f6e8da4f7ebecdc0597e04072eab87b0eeca763bfa429e4e447a",
                "df718b59ec9fc10a4b6712c68aa29492a6b9e986e0affd9005292b218102fe64"),
        Profile(135, 2063,
                "765a514b41879e5898c0f670e8bb0c9cb0217ddcd4fdf8e7a59b3ac385fa4728",
                "ef10b209c37ee59b21e961f87c0fdf6de3d2ec70697f0d1bc764f2bd49df8dca"),
    ),
    "pdelayst": (
        Profile(134, 2063,
                "b72c2949b085b6c257387ec85e371cf10539d005b268e6427712f514b1bcdfe8",
                "710c12c70d489dfc1492ad1c40ba8fe0cc264d51f25535be3f95e4c3460a6cf8"),
        Profile(134, 2063,
                "f3128a27e1bed287eb853cab1689f0b470bf7cec85daf7721b512d17f91d2d77",
                "f00403f51d8e7377f881e7e1b0f26fb2081e49c5adc67c4a6f92885fbe9f8d38"),
    ),
    "preflectst": (
        Profile(136, 2061,
                "9127cfb8c41d6f0f352e07d6958fe1c926131616954c054b99076bf9953a4832",
                "4f00fbd799b1562207cb5ad800c0def6afda4e2f6fbc2c2a57c5aee446caa36d"),
        Profile(136, 2061,
                "07cfc8a08bd627500b306940e2d662886f01b5f9b8fd48d16cd5741941e41a8e",
                "189099b10ee7f2b98bdd9f72fe16690e11398c002079a2a08c3662ff4ec25f3f"),
    ),
    "ampegst": (
        Profile(128, 2248,
                "f31fe8e497b0794d99225ae3b125f08dc446ab53abe2a39fcd61569ac161ba86",
                "dfb0a4ae3ce5c82845da28e27c7f25a10e0d527d1a0dec7d3a726562a1367251"),
        Profile(128, 2248,
                "8034285149328d72958b38df7f39f33ecb8167c3bb4754377108537d5b4db35f",
                "e6304dfeb39052aa0f70f046135205f6b134fd74c7e6f53657db20e442728152"),
    ),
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
    "realverbst": (
        Profile(57, 2066,
                "ddf500cc90cf544dbb8ae2c7d9f7d59901f7a81634bff33814890aed2468a9a3",
                "187d4fe7c6d1d16aa522483b6b5ef9ed5dff33ba29b6ecf52b9077efcce0e744"),
        Profile(57, 2066,
                "422acb9b3b59381d7090af396933e872f377a3cf9dadefcdc5ea425711a64545",
                "68003d29018af48e840a60fd2d120fbbaba4701b8ded26c1112d40149a533409"),
    ),
    "cs1st": (
        Profile(58, 2064,
                "094f301804fda2b8a6322b5d60fa629bccf3eb9f0b99f1ebf08f1ba35b281ab3",
                "841cfad0cfef29b719e67604953dbdd9f95a0a75398f740fce4a5268aca3ca07"),
        Profile(58, 2064,
                "714a11d85b6b1c8ead51f04146dd0cf65b2d244e2cb063aff39f3ec6ff2e9192",
                "9ebe333803092673ddbfca7ccea12985ae42471f1847f3014e23f479baf36798"),
    ),
    "rawst": (
        Profile(59, 2169,
                "2ceb455bece4254613215cbd2443d1c18254090caad1b5651f9403468f895b34",
                "7e715b5ba5014a913d9bb08a940d23cf0b956c7b96803fa62ae74a46e44e6aba"),
        Profile(59, 2169,
                "20c396b05d23b22d41a0e65a931223a2959954ec43cc6b1f56103c6cacf73859",
                "e53f5906a16c8846ea8d60f8430df9cbdbb27ab24513ffaa364cfae0c43678aa"),
    ),
    "ua610bst": (
        Profile(61, 2122,
                "5ff97d80515a1225117fe6587b461c37f29bca548be7e2ac0f74471c288cd00f",
                "289010199d31ee680bd40918a847e84876fd070316c352ce93889abfba791102"),
        Profile(61, 2122,
                "faf7fb15cea06cf80c42b8bb214f7b9bb730605bfc47652241c94154a10f2888",
                "437d6a217ccdaf5522db259cc8ef34b6c7909aa6983f52d36ef83ce756e33100"),
    ),
    "subsynthst": (
        Profile(60, 2226,
                "4134cddfdc8eaa94ab0b6bed839b527d20fad882b7ac746d863d7e42591a6f1d",
                "46775fcb6328b6569333bb2fa1ed42f12303cdc01ca5a5c56c23008a6313bd71"),
        Profile(60, 2226,
                "e6e41b9fd11c08dc4dbaf58addef4e35f4064d4f122782e9a811b36a6c8e5c08",
                "a2b2d00f0eb8c1b81a7ba42b176f5768c48d25eb2254e8521ce5ac0468415e1f"),
    ),
    "moogst": (
        Profile(62, 2091,
                "aaf24bca2ad1fac6719afb1440e3cadcac4c4f40491f9be0853402a11cbe0b34",
                "4ee84f86ecea2e99cb3e4f01286473473ca7351f439e6c7a5bacf147fa5866c0"),
        Profile(62, 2091,
                "24541eea57a800902e7452a1f121433bb4d4af5ea3733a17aef128e43318c45a",
                "10037df654143cfb5dbbb61d616f45f6602ae5170d50603a04e95a341edfbd54"),
    ),
    "moogsest": (
        Profile(63, 2091,
                "c1e6501ecd257c967beffa19cb3d27e97572a9f22eb8f021e56cbc0bd9f4d468",
                "41f70b913bc43e50b110f2404aab46303fd5705b0d1c6466995b4fc7b57c0947"),
        Profile(63, 2091,
                "e83ea151224b686bd9ca0cb5ea82f5aba79841c1501957cd1e8144810bcd2eb3",
                "6136c6f9525c44686dcda6177b4bbc0bfc199467bb88e871ae9c0251e09aa3af"),
    ),
    "moogxlst": (
        Profile(64, 2222,
                "a739d5a006e357add6be05afd0610142339e103d9b9096fa9cbe72d4dd13d0bf",
                "ed9b84e9b5ae486a88d9c4c590fc1782fcb1c4b03a4feee43a634726f695c846"),
        Profile(64, 2222,
                "dc4f782b9989e26f0e7b33f9941931d730fcc0bdf631db4ed74e814565963472",
                "3406b1ae9b6777abf9155eb30c7171fcca5fabffdaf6521652c9ca0c9f90f396"),
    ),
}
