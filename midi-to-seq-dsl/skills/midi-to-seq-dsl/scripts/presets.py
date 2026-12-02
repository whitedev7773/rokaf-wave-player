"""Wave Player synthesis approximations; GM program numbers are zero-based."""
import re

PRESETS = {
    "piano": "~sin1:0.7 +sin2:0.2 +sin3:0.1 !a2 !d900 !s20 !r220",
    "electric_piano": "~sin1:0.65 +sin2:0.25 +sin4:0.1 !a3 !d1100 !s35 !r260",
    "chromatic": "~sin1:0.65 +sin2:0.2 +sin3:0.15 !a1 !d500 !s10 !r250",
    "organ": "~sin1:0.55 +sin2:0.25 +sin3:0.2 !a15 !d100 !s85 !r100",
    "guitar": "~tri1:0.7 +sin2:0.2 +sin3:0.1 !a2 !d650 !s20 !r120",
    "bass": "~sin1:0.7 +tri1:0.2 +sin2:0.1 !a2 !d450 !s45 !r100",
    "strings": "~saw1:0.35 +tri1:0.45 +sin2:0.2 !a120 !d250 !s75 !r250",
    "brass": "~saw1:0.4 +sin1:0.4 +sin2:0.2 !a45 !d180 !s70 !r120",
    "reed": "~sqr1:0.25 +sin1:0.6 +sin3:0.15 !a45 !d180 !s75 !r100",
    "flute": "~sin1:0.8 +sin2:0.15 +noise1:0.05 !a45 !d160 !s80 !r100",
    "synth": "~saw1:0.35 +tri1:0.45 +sin2:0.2 !a15 !d250 !s65 !r150",
    "fallback": "~sin1:0.8 +sin2:0.2 !a10 !d350 !s60 !r120",
    "kick": "~sin0.5:0.8 +noise1:0.2 !a1 !d120 !s0 !r35",
    "snare": "~noise1:0.75 +tri1:0.25 !a1 !d130 !s0 !r50",
    "rim": "~noise1:0.4 +tri2:0.6 !a1 !d35 !s0 !r20",
    "clap": "~noise1:0.9 +tri1:0.1 !a1 !d160 !s0 !r50",
    "closed_hat": "~noise2:0.9 +sqr3:0.1 !a1 !d45 !s0 !r20",
    "open_hat": "~noise2:0.9 +sqr3:0.1 !a1 !d350 !s0 !r100",
    "tom": "~sin0.5:0.75 +noise1:0.25 !a1 !d220 !s0 !r50",
    "cymbal": "~noise2:0.85 +sqr3:0.15 !a1 !d700 !s0 !r150",
    "percussion": "~noise1:0.5 +tri1:0.5 !a1 !d150 !s0 !r50",
}

def preset_for(program, drum=None):
    if drum is not None:
        if drum in (35, 36): name = "kick"
        elif drum in (38, 40): name = "snare"
        elif drum == 37: name = "rim"
        elif drum == 39: name = "clap"
        elif drum in (42, 44): name = "closed_hat"
        elif drum == 46: name = "open_hat"
        elif drum in (41, 43, 45, 47, 48, 50): name = "tom"
        elif drum in (49, 51, 52, 53, 55, 57, 59): name = "cymbal"
        else: name = "percussion"
    elif program < 8: name = "electric_piano" if program in (2, 4, 5) else "piano"
    elif program < 16: name = "chromatic"
    elif program < 24: name = "organ"
    elif program < 32: name = "guitar"
    elif program < 40: name = "bass"
    elif program < 56: name = "strings"
    elif program < 64: name = "brass"
    elif program < 72: name = "reed"
    elif program < 80: name = "flute"
    elif program < 104: name = "synth"
    else: name = "fallback"
    return PRESETS[name]

def half_frequency(preset):
    # Notes below MIDI 12 need an octave shift for the player; compensate all oscillators.
    def halve(match):
        return match.group(1) + format(float(match.group(2) or 1) / 2, "g")
    return re.sub(r"([~+](?:sin|tri|saw|sqr|noise))([0-9.]*)", halve, preset)
