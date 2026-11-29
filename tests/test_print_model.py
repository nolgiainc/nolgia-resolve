# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""The 2383 print model (grading/print_model.py) against the numpy study it was ported from, its grey scale, its
cube, and every other look of the library unchanged."""

import hashlib
import math
import os
import shutil
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401  (puts the plugin on sys.path)

from nolgia_resolve.grading import colour as C
from nolgia_resolve.grading import library, looks
from nolgia_resolve.grading import print_model as PM

# Made once on 2026-11-29 from the numpy study this model was ported from (NOLGIA's print-model study, round 3:
# model3.look(di, tune.TUNED3) in numpy; the timed rows with TUNED3's timing set to the warm and cool printer points),
# run against main a459ffb's colour.py. The inputs are spread over the cube: greys (scene stops and code values), the
# six hue families at three exposures, skin, very dark, very bright, out of Rec.709 and the cube's corners, and points
# of the 33-point lattice. Each row: label, DWG/DI in, DWG/DI out (unclamped, as the look function gives it).
REFERENCE = (
    ('grey -8 stops', (0.007343626, 0.007343626, 0.007343626), (0.018592870, 0.021960439, 0.026449135)),
    ('grey -6 stops', (0.029356418, 0.029356418, 0.029356418), (0.022710895, 0.026798236, 0.032222461)),
    ('grey -4 stops', (0.092570924, 0.092570924, 0.092570924), (0.042201916, 0.048668485, 0.057219176)),
    ('grey -2 stops', (0.201441540, 0.201441540, 0.201441540), (0.137143529, 0.147948575, 0.162169381)),
    ('grey -1 stops', (0.266897940, 0.266897940, 0.266897940), (0.243616181, 0.252672715, 0.263938104)),
    ('grey +0 stops', (0.336043272, 0.336043272, 0.336043272), (0.364048388, 0.369087940, 0.373648085)),
    ('grey +1 stops', (0.407199544, 0.407199544, 0.407199544), (0.470522684, 0.472292046, 0.470920324)),
    ('grey +2 stops', (0.479407515, 0.479407515, 0.479407515), (0.559254931, 0.558821698, 0.553170096)),
    ('grey +4 stops', (0.625171731, 0.625171731, 0.625171731), (0.696292875, 0.693319142, 0.682989280)),
    ('grey +6 stops', (0.771550506, 0.771550506, 0.771550506), (0.774309378, 0.771744536, 0.763613573)),
    ('grey code 0.00', (0.000000000, 0.000000000, 0.000000000), (0.017297129, 0.020439328, 0.024603659)),
    ('grey code 0.25', (0.250000000, 0.250000000, 0.250000000), (0.213972712, 0.223837317, 0.236405221)),
    ('grey code 0.50', (0.500000000, 0.500000000, 0.500000000), (0.581790669, 0.580858427, 0.574224746)),
    ('grey code 0.75', (0.750000000, 0.750000000, 0.750000000), (0.766792552, 0.764006408, 0.755175838)),
    ('grey code 1.00', (1.000000000, 1.000000000, 1.000000000), (0.805082674, 0.804568673, 0.802840507)),
    ('red, Rec.709 sat 0.6, -2 stops', (0.232490852, 0.186535557, 0.184971089), (0.189148592, 0.143930232, 0.148404703)),
    ('red, Rec.709 sat 0.6, +0 stops', (0.370272980, 0.319198692, 0.317412196), (0.418263498, 0.355527388, 0.353593148)),
    ('red, Rec.709 sat 0.6, +2 stops', (0.514537761, 0.461996665, 0.460144453), (0.601537635, 0.547475705, 0.538583831)),
    ('yellow, Rec.709 sat 0.6, -2 stops', (0.199054510, 0.195570267, 0.154121922), (0.136475256, 0.134626855, 0.114014286)),
    ('yellow, Rec.709 sat 0.6, +0 stops', (0.333366144, 0.329445026, 0.281307868), (0.361923780, 0.352284304, 0.299780268)),
    ('yellow, Rec.709 sat 0.6, +2 stops', (0.476646498, 0.472598488, 0.422431039), (0.557323297, 0.545278652, 0.495569397)),
    ('green, Rec.709 sat 0.6, -2 stops', (0.172013240, 0.203674622, 0.159957097), (0.068470917, 0.130009551, 0.112730094)),
    ('green, Rec.709 sat 0.6, +0 stops', (0.302462747, 0.338541183, 0.288280097), (0.249478515, 0.339363869, 0.294830497)),
    ('green, Rec.709 sat 0.6, +2 stops', (0.444597444, 0.481981748, 0.429760346), (0.497329704, 0.534986821, 0.492419805)),
    ('cyan, Rec.709 sat 0.6, -2 stops', (0.176997431, 0.209531681, 0.210284564), (0.064894575, 0.146111603, 0.166200943)),
    ('cyan, Rec.709 sat 0.6, +0 stops', (0.308246516, 0.345063915, 0.345899429), (0.242314319, 0.358014238, 0.371116075)),
    ('cyan, Rec.709 sat 0.6, +2 stops', (0.450622878, 0.488695240, 0.489554326), (0.504238265, 0.548405785, 0.550085997)),
    ('blue, Rec.709 sat 0.6, -2 stops', (0.206416217, 0.213099579, 0.262327648), (0.139303601, 0.168165066, 0.233150254)),
    ('blue, Rec.709 sat 0.6, +0 stops', (0.341599483, 0.349017686, 0.402342917), (0.363536851, 0.380393410, 0.436221412)),
    ('blue, Rec.709 sat 0.6, +2 stops', (0.485130999, 0.492758885, 0.547219633), (0.557445913, 0.564738980, 0.598433253)),
    ('magenta, Rec.709 sat 0.6, -2 stops', (0.233394384, 0.198112136, 0.242271430), (0.188463367, 0.160865577, 0.214004000)),
    ('magenta, Rec.709 sat 0.6, +0 stops', (0.371254589, 0.332307202, 0.380861472), (0.416352406, 0.369399504, 0.421415885)),
    ('magenta, Rec.709 sat 0.6, +2 stops', (0.515541044, 0.475553765, 0.525349544), (0.598355308, 0.555642107, 0.587331724)),
    ('skin light, lit', (0.407076320, 0.387399771, 0.371913872), (0.474288381, 0.450353148, 0.432534708)),
    ('skin light, shade', (0.299566732, 0.276799320, 0.260930789), (0.306484104, 0.277427466, 0.264833048)),
    ('skin dark', (0.274715526, 0.248180545, 0.226955357), (0.262841824, 0.229111660, 0.212467419)),
    ('skin warm, bright', (0.465649490, 0.443444876, 0.422181697), (0.547873928, 0.521523448, 0.496819325)),
    ('very dark, neutral code', (0.030000000, 0.030000000, 0.030000000), (0.022839401, 0.026949258, 0.032398128)),
    ('very dark, warm code', (0.050000000, 0.035000000, 0.020000000), (0.028285104, 0.028337389, 0.030791716)),
    ('very dark, blue code', (0.020000000, 0.030000000, 0.080000000), (0.020381151, 0.030589438, 0.047917992)),
    ('black code 0.01', (0.010000000, 0.010000000, 0.010000000), (0.019070725, 0.022521573, 0.027130581)),
    ('very bright, warm code', (0.950000000, 0.900000000, 0.820000000), (0.798754391, 0.790809165, 0.765824763)),
    ('very bright, sky code', (0.800000000, 0.880000000, 0.970000000), (0.757029895, 0.780255522, 0.788515262)),
    ('very bright, yellow code', (1.000000000, 1.000000000, 0.600000000), (0.745229938, 0.541307523, -18.537223368)),
    ('very bright, +8 stops grey', (0.918083857, 0.918083857, 0.918083857), (0.800623103, 0.799608109, 0.796273805)),
    ('corner red', (1.000000000, 0.000000000, 0.000000000), (0.787501090, 0.760233951, 0.752859543)),
    ('corner green', (0.000000000, 1.000000000, 0.000000000), (0.364725862, 0.482435119, 0.489328247)),
    ('corner blue', (0.000000000, 0.000000000, 1.000000000), (0.716486801, 0.644895958, 0.718062597)),
    ('corner yellow', (1.000000000, 1.000000000, 0.000000000), (0.745230067, 0.541309570, -18.537155731)),
    ('corner cyan', (0.000000000, 1.000000000, 1.000000000), (0.365690700, 0.498879761, 0.533757626)),
    ('corner magenta', (1.000000000, 0.000000000, 1.000000000), (0.488600669, -0.004229346, 0.475219807)),
    ('DWG red outside Rec.709', (0.620000000, 0.300000000, 0.300000000), (0.627625932, 0.460483264, 0.457914198)),
    ('DWG green outside Rec.709', (0.300000000, 0.600000000, 0.250000000), (0.250621032, 0.390053692, 0.243531709)),
    ('DWG blue outside Rec.709', (0.300000000, 0.320000000, 0.700000000), (0.420629999, 0.285771496, 0.521488010)),
    ('DWG cyan outside Rec.709', (0.200000000, 0.550000000, 0.600000000), (0.338308906, 0.471643941, 0.507682190)),
    ('lattice point 31/32 7/32 28/32', (0.968750000, 0.218750000, 0.875000000), (0.778123824, 0.725677492, 0.765227864)),
    ('lattice point 5/32 13/32 9/32', (0.156250000, 0.406250000, 0.281250000), (0.215216240, 0.344616015, 0.255094086)),
    ('lattice point 7/32 28/32 11/32', (0.218750000, 0.875000000, 0.343750000), (0.339019168, 0.461948373, 0.435597928)),
    ('lattice point 23/32 25/32 20/32', (0.718750000, 0.781250000, 0.625000000), (0.709388606, 0.718277971, 0.641277599)),
    ('lattice point 25/32 15/32 17/32', (0.781250000, 0.468750000, 0.531250000), (0.759130329, 0.648636746, 0.649895632)),
    ('lattice point 17/32 29/32 24/32', (0.531250000, 0.906250000, 0.750000000), (0.365738314, 0.494154223, 0.521561301)),
    ('lattice point 7/32 1/32 30/32', (0.218750000, 0.031250000, 0.937500000), (0.665269107, 0.589600818, 0.674639378)),
    ('lattice point 17/32 6/32 23/32', (0.531250000, 0.187500000, 0.718750000), (0.472535828, 0.203864898, 0.485990422)),
    ('lattice point 2/32 4/32 2/32', (0.062500000, 0.125000000, 0.062500000), (0.017693160, 0.053899809, 0.045065318)),
    ('lattice point 32/32 18/32 3/32', (1.000000000, 0.562500000, 0.093750000), (0.788305987, 0.762703396, 0.752920307)),
)
REFERENCE_WARM = (
    ('grey -8 stops', (0.007343626, 0.007343626, 0.007343626), (0.019064844, 0.021613922, 0.024928626)),
    ('grey -2 stops', (0.201441540, 0.201441540, 0.201441540), (0.140312786, 0.146934809, 0.154988491)),
    ('grey +0 stops', (0.336043272, 0.336043272, 0.336043272), (0.367576871, 0.368679944, 0.366434060)),
    ('grey +1 stops', (0.407199544, 0.407199544, 0.407199544), (0.473398056, 0.472018216, 0.464878651)),
    ('grey +4 stops', (0.625171731, 0.625171731, 0.625171731), (0.697899628, 0.693081877, 0.679247016)),
    ('grey code 0.50', (0.500000000, 0.500000000, 0.500000000), (0.584094972, 0.580643007, 0.569328421)),
    ('red, Rec.709 sat 0.6, +0 stops', (0.370272980, 0.319198692, 0.317412196), (0.421834873, 0.355318427, 0.346661642)),
    ('green, Rec.709 sat 0.6, +0 stops', (0.302462747, 0.338541183, 0.288280097), (0.273919270, 0.340359380, 0.289176364)),
    ('skin light, shade', (0.299566732, 0.276799320, 0.260930789), (0.310774226, 0.277381470, 0.257617484)),
    ('corner green', (0.000000000, 1.000000000, 0.000000000), (0.364809046, 0.481523757, 0.486163352)),
)
REFERENCE_COOL = (
    ('grey -8 stops', (0.007343626, 0.007343626, 0.007343626), (0.018199318, 0.022389147, 0.027881611)),
    ('grey -2 stops', (0.201441540, 0.201441540, 0.201441540), (0.134498053, 0.149606457, 0.168566195)),
    ('grey +0 stops', (0.336043272, 0.336043272, 0.336043272), (0.361055872, 0.370209322, 0.379709679)),
    ('grey +1 stops', (0.407199544, 0.407199544, 0.407199544), (0.468085572, 0.473146722, 0.475959957)),
    ('grey +4 stops', (0.625171731, 0.625171731, 0.625171731), (0.694901489, 0.693850519, 0.686077864)),
    ('grey code 0.50', (0.500000000, 0.500000000, 0.500000000), (0.579837786, 0.581531960, 0.578313605)),
    ('red, Rec.709 sat 0.6, +0 stops', (0.370272980, 0.319198692, 0.317412196), (0.415249320, 0.356550885, 0.359575936)),
    ('green, Rec.709 sat 0.6, +0 stops', (0.302462747, 0.338541183, 0.288280097), (0.219163954, 0.339145229, 0.299685782)),
    ('skin light, shade', (0.299566732, 0.276799320, 0.260930789), (0.302865011, 0.278377742, 0.271170015)),
    ('corner green', (0.000000000, 1.000000000, 0.000000000), (0.364593468, 0.483090685, 0.491724164)),
)

# The timings the warm and cool rows above were made with (looks.TIMING_2383_WARM and _COOL, printer points R G B).
STUDY_TIMING_WARM = (-0.39, -0.09, 0.92)
STUDY_TIMING_COOL = (0.37, -0.02, -0.75)

# The study's own figures for this model (round 3, its probes' grey ramp, display code through CST OUT, 3 decimals).
STUDY_GREY = (0.439, 0.457, 0.471)        # scene 0.18
STUDY_LEAN_MINUS_2 = (-0.018, 0.023)      # R-G, B-G at 2 stops under: cool shadows
STUDY_LEAN_MAX = 0.026                    # the largest |R-G| or |B-G| on its grey ramp, -8 to +8 stops (at -1 stop)

# Every other look's cube, hashed on main (a459ffb, 0.3.6) before the 2383 print was rebuilt.
MAIN_CUBES = {  # slug: (sha256 of cube_text(look, 33, "dwg"), sha256 of cube_text(look, 9, "acescct"))
    'fujifilm-3513di-print': ('c0d789eedcea06a7d5d1859b292042dd9fa149bea223ec2c45a5e0077bf82559',
                                '1a91aad48039d4ca33a8a4818c01f139c15e537e7aef162aa170901af22c64e5'),
    'classic-print': ('8f3a898bd9d325e3008b8adbaf47b51247038eadfa7a6b4796ae49031e174d79',
                        'e3068f4d75606751c61060cdec2ffbec302675e02e3f2abe7373a1e71041655b'),
    'kodak-vision3-50d-5203': ('98577aff4a67743c51116666906ce0f5001707a41b4e43eca1564a56eb6d666a',
                                 '4b12742f3644583d42dca19dd81e126c49b9869a845df7a3b74efb6311a1f53b'),
    'kodak-vision3-250d-5207': ('751fc30414a4e7f71f99462513de88a7a54b042a94b1d22fa117d85f2c876a79',
                                  '8a75b724797ea9ca97729695fd540551d5a04509f69edd7bef151e208ffbcb05'),
    'kodak-vision3-200t-5213': ('bf1271cd46859eaf58e225eaaa89db96e09190f4a4781cf3439291de3e99afcf',
                                  '74ed4b3a732e23b6e92e35608bf6c06427349afb105a909f7c0589d3514062ae'),
    'kodak-vision3-500t-5219': ('c990309b1ded068092ec78fc46d1ecc865de341a640b12639e856af7e78684db',
                                  '93d369ceef0b50a3be13f0dda8f31611f94f67a9504bb5f816c93fc76d3c948b'),
    'fujifilm-eterna-250d-8563': ('304838e4f0fecf4fcab7a6ac2feb2641fa76bc47d6723dd728768381dd892db6',
                                    '64db4a9261f7ea77edfa3533bc03f9856fe163dd3efcbfbce2ec0ea55cf9161b'),
    'fujifilm-eterna-vivid-160': ('7dc129f59b74b5971858334b697fcf1c36126b9567e0b1f0f7e518c7d84779ab',
                                    '697712a1aded577910347c9b8815573cb5abbf3742a67bbff460d2301d8043f4'),
    'kodak-portra-400': ('3d91d7a82f2a755f55d64089614d762ec38b8c3aa7a3b79e77c22578d6b8b2bf',
                           '79d433187788b5d5dc0b46f04b9ffdfc6772a7c4e7bedfcea46cfbaf7ff44f11'),
    'kodak-ektar-100': ('441cd9c80a7e2484f5e086e4bc6c9b1c9ae2afd4fced9f39105e4050ef71d92d',
                          'dc0b0f5c912ba02c6f7cfd44fe323345e5c161e5233872ab41f5aa5d572f6c7b'),
    'fujifilm-superia-xtra-400': ('7f8d72313fcfaf09de51bdfe8909330d32f33f873166b115c7fa34ac8e4b4580',
                                    'f260d79efb1aaf63303773d28693b6cfa6cb4c5ac6ab6cf398b8335cdd33aef6'),
    'fujifilm-velvia-50': ('70926b8766f70c4a76c20a225efe578710d8102c2e6cfd72a2afe5903c23e740',
                             '0cab9d0d5779a3ddc94b851c1637a9ab4a997cc8f726003a34291970e8fd901e'),
    'fujifilm-provia-100f': ('34306fb133510ba85b79e03f05c9542c51b16a7bb829a2cfd0567ef9428f5692',
                               '0420f55474222b4ed449c181c439cff828193ae76a1eeb50c9174465f5bb2e09'),
    'bleach-bypass': ('9cabd54a4a9415de7df94175dcc9454f57d930d6ead481dfa774ed324dae906b',
                        'efe13dae08e5aebc062cb089eef7c978bfe7efb2af36441d086aeaeca2e9908d'),
    'cross-process': ('4039e22f6e7816541fb590f9b511b660c45c1170c346677991c4b6732a18a4f9',
                        '4f5222901f4bc238523a5ba953979a18349de49e1cf47b0fc269c8165ae98805'),
    'kodak-tri-x-400': ('a521771f91d1027e2ed2df8ce74954bb83b32a31b588e095b147deb425f399f8',
                          'bdc64d500b86849cda5013f046501044c6c73ff9638d20a0c9f4e9372a901767'),
    'ilford-hp5-plus': ('d73476eaec521a83de65046841feaccbe345cc3fb9bdf1fd8b2e8c02913b982a',
                          '58e577a1ae0a6889b0df383e6ce94a8fd49a2d72b8d0ec4fbf8fd70f4a4bac2a'),
    'ilford-ortho-plus-80': ('f3bdfdb8ecf7ba6cd1dc7d9440c78423c60f6f5b4fbd47daec59ef94e28c94dd',
                               '8636d0ca4cd8badc715e647543fee56e0e0b77a9271f2bb62ff1a3298504b229'),
    'neutral-film': ('9bc00b06b2f2cf578530e3e956bc668d01bc968375e43863d52fff428e414c12',
                       '723a786e63ad1894f2b34ef79fcc847cf3de05d62fe193c72ca9a48a64c7e9d5'),
    'teal-orange': ('3d16bb1d82212e87cd0ebae260609c1885f5525ee4c287d7153eedd651d30ed6',
                      '32678f8791511fd577dcf481924ac2373a91d2834dfbbbfd9cddebd72f799c62'),
    'faded-film': ('2d4422824ee92b8469062550c53874bac4da504bdb7a8ca71dc61888d3833c3d',
                     '0303144ee145787dbd22595e9cb4a3e8103584de6d352cc568e55681510ea8dc'),
    'day-for-night': ('b3eda73542b0680bf51186c12d39f827e65d7b3b49e16a53220884d28ffd2c35',
                        '22d896cc93232336bd5e348264143fd6f6c1dbc14f25f716754909d4fc0015e7'),
    'golden-hour': ('c27ea05a4251ad5fe849909bf8236b3510a5ed909de28d18e9cdb36fc00805fa',
                      '8138481e402c7be00707dfc5e51165c6ed1c53b3ba9201ced56e1ab0911f3e51'),
}

PRINTS = ("kodak-2383-print", "kodak-2383-print-warm", "kodak-2383-print-cool")


def grey_di(stops):
    return [C.di_encode(c) for c in C.mat_vec(C.REC709_TO_DWG, [0.18 * 2.0 ** stops] * 3)]


def ramp(f, step=1.0 / 3.0):
    n = int(round(16 / step))
    return [C.dwg_to_display(f(grey_di(-8.0 + i * step))) for i in range(n + 1)]


class StudyTest(unittest.TestCase):
    """The pure Python model equals the numpy study's: within 0.0005 in the working code value (DI)."""

    def check(self, f, rows):
        worst = 0.0
        for label, di, want in rows:
            got = f(list(di))
            for a, b in zip(got, want):
                self.assertFalse(math.isnan(a), label)
                worst = max(worst, abs(a - b))
                self.assertAlmostEqual(a, b, delta=0.0005, msg=label)
        return worst

    def test_equals_the_study(self):
        self.assertGreaterEqual(len(REFERENCE), 60)
        self.assertLess(self.check(PM.print_look(), REFERENCE), 1e-6)

    def test_the_library_look_is_the_model(self):
        self.check(looks.BY_SLUG["kodak-2383-print"].function, REFERENCE)

    def test_timed_prints_equal_the_study(self):
        self.assertEqual(looks.TIMING_2383_WARM, STUDY_TIMING_WARM)
        self.assertEqual(looks.TIMING_2383_COOL, STUDY_TIMING_COOL)
        self.check(looks.BY_SLUG["kodak-2383-print-warm"].function, REFERENCE_WARM)
        self.check(looks.BY_SLUG["kodak-2383-print-cool"].function, REFERENCE_COOL)


class GreyScaleTest(unittest.TestCase):
    def test_eighteen_percent_grey(self):
        grey = C.dwg_to_display(PM.print_look()(grey_di(0.0)))
        for got, want in zip(grey, STUDY_GREY):
            self.assertAlmostEqual(got, want, delta=0.0006)

    def test_neutral_by_construction(self):
        """With the named drift at zero the grey scale is Kodak's neutral aim: R = G = B, -8 to +8 stops."""
        with mock.patch.object(PM, "DRIFT_K", (0.0, 0.0, 0.0)), mock.patch.object(PM, "DRIFT_X0", (0.0, 0.0, 0.0)):
            for rgb in ramp(PM.print_look()):
                self.assertLess(max(rgb) - min(rgb), 1e-4, rgb)

    def test_lean_within_the_study(self):
        """With the drift the grey scale leans as the study's: cool shadows, never more than its own largest lean."""
        out = ramp(PM.print_look())
        worst = max(max(abs(r - g), abs(b - g)) for r, g, b in out)
        self.assertLessEqual(worst, STUDY_LEAN_MAX + 0.001)
        r, g, b = C.dwg_to_display(PM.print_look()(grey_di(-2.0)))
        self.assertAlmostEqual(r - g, STUDY_LEAN_MINUS_2[0], delta=0.001)
        self.assertAlmostEqual(b - g, STUDY_LEAN_MINUS_2[1], delta=0.001)

    def test_monotonic_on_greys(self):
        for slug in PRINTS:
            f = looks.BY_SLUG[slug].function
            for space in ("display", "di"):
                prev = None
                for i in range(0, 1001):
                    di = grey_di(-10.0 + i * 0.02)
                    out = f(di)
                    out = C.dwg_to_display(out) if space == "display" else out
                    if prev is not None:
                        for a, b in zip(out, prev):
                            self.assertGreaterEqual(a, b - 1e-12, (slug, space, i))
                    prev = out
        # and up the cube's own grey axis, code 0 to 1
        prev = None
        for i in range(0, 257):
            out = PM.print_look()([i / 256.0] * 3)
            if prev is not None:
                for a, b in zip(out, prev):
                    self.assertGreaterEqual(a, b - 1e-12, i)
            prev = out


class CubeTest(unittest.TestCase):
    def values(self, text):
        rows = [l for l in text.splitlines() if l and (l[0].isdigit() or l[0] == "-")]
        return rows, [float(v) for row in rows for v in row.split()]

    def test_cube_holds_only_what_a_cube_may(self):
        text = looks.cube_text(looks.BY_SLUG["kodak-2383-print"], 33)
        rows, vals = self.values(text)
        self.assertEqual(len(rows), 33 ** 3)
        self.assertNotIn("nan", text.lower())
        self.assertNotIn("inf", text.lower())
        self.assertTrue(all(0.0 <= v <= 1.0 for v in vals))
        for slug in PRINTS[1:]:
            for space in ("dwg", "acescct"):
                text = looks.cube_text(looks.BY_SLUG[slug], 9, space)
                rows, vals = self.values(text)
                self.assertEqual(len(rows), 9 ** 3)
                self.assertFalse(any(math.isnan(v) or not 0.0 <= v <= 1.0 for v in vals), (slug, space))

    def test_every_value_of_the_model_is_a_number(self):
        f = PM.print_look()
        n = 12
        for b in range(n + 1):
            for g in range(n + 1):
                for r in range(n + 1):
                    out = f([r / n, g / n, b / n])
                    self.assertFalse(any(math.isnan(v) or math.isinf(v) for v in out), (r, g, b))


class FileNameTest(unittest.TestCase):
    """A rebuilt look gets a file name of its own: a clip graded with the earlier cube keeps it."""

    def test_rebuilt_prints_have_their_own_file(self):
        for slug in PRINTS:
            look = looks.BY_SLUG[slug]
            self.assertTrue(looks.file_stem(look).endswith(" NOLGIA v2"), slug)
            self.assertTrue(looks.file_name(look).endswith(" NOLGIA v2.cube"), slug)
        self.assertEqual(looks.file_name(looks.BY_SLUG["kodak-2383-print"]), "Looks/Print/Kodak 2383 print NOLGIA v2.cube")
        for look in looks.LOOKS:
            if look.slug not in PRINTS:
                self.assertIsNone(look.file_version, look.slug)
                self.assertFalse(looks.file_stem(look).endswith(" v2"), look.slug)

    def test_an_earlier_cube_is_left_alone(self):
        root = tempfile.mkdtemp(prefix="nolgia-lut-")
        try:
            folder = os.path.join(root, library.SUBFOLDER, "Looks", "Print")
            os.makedirs(folder)
            old = os.path.join(folder, "Kodak 2383 print NOLGIA.cube")
            with open(old, "w", encoding="utf-8") as handle:
                handle.write("the earlier cube\n")
            path = library.install_look(root, looks.BY_SLUG["kodak-2383-print"], 1.0, size=3)
            self.assertEqual(path, "NOLGIA Grade/Looks/Print/Kodak 2383 print NOLGIA v2.cube")
            with open(old, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "the earlier cube\n")
        finally:
            shutil.rmtree(root, ignore_errors=True)


class OtherLooksTest(unittest.TestCase):
    def test_every_other_look_is_unchanged(self):
        self.assertEqual(sorted(MAIN_CUBES), sorted(l.slug for l in looks.LOOKS if l.slug not in PRINTS))
        for slug, (dwg33, aces9) in MAIN_CUBES.items():
            look = looks.BY_SLUG[slug]
            self.assertEqual(hashlib.sha256(looks.cube_text(look, 33).encode("utf-8")).hexdigest(), dwg33, slug)
            self.assertEqual(hashlib.sha256(looks.cube_text(look, 9, "acescct").encode("utf-8")).hexdigest(), aces9, slug)


if __name__ == "__main__":
    unittest.main()
