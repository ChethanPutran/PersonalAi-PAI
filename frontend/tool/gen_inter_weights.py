"""Make fixed-weight Inter files from the bundled variable font (design PAI-FE-011).

Flutter draws a variable font at its default weight unless every TextStyle sets a 'wght' variation, so medium and
semibold text came out regular. Static instances registered per weight in pubspec.yaml fix that on every platform.

Run from frontend/: python3 tool/gen_inter_weights.py   (needs fontTools: pip install fonttools)
"""
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

SRC = 'assets/fonts/Inter-Variable.ttf'
WEIGHTS = {400: 'Regular', 500: 'Medium', 600: 'SemiBold', 700: 'Bold'}

for weight, name in WEIGHTS.items():
    font = instantiateVariableFont(TTFont(SRC), {'wght': weight, 'opsz': 14}, updateFontNames=False)
    font['OS/2'].usWeightClass = weight
    font.save(f'assets/fonts/Inter-{name}.ttf')
    print(f'assets/fonts/Inter-{name}.ttf')
