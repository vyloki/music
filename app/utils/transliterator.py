"""
Wave - Indic to English (Romanized/Tanglish) Transliterator
Converts Telugu, Tamil, Devanagari (Hindi), Kannada, Gurmukhi (Punjabi),
and Malayalam script lyrics into natural, readable English spelling.
"""

import re
import unicodedata


def transliterate_indic_to_english(text: str) -> str:
    """
    Transliterate Telugu, Tamil, Devanagari, Kannada, Gurmukhi, and Malayalam
    Unicode script into natural, readable English phonetic spelling (Latin/Roman script).
    """
    if not text:
        return ""

    # Normalize decomposed Nukta characters if needed (NFC keeps canonical forms;
    # we handle both precomposed and combining Nukta explicitly below).
    has_indic = any('\u0900' <= ch <= '\u0D7F' for ch in text)
    if not has_indic:
        return text

    # Normalize precomposed Devanagari/Gurmukhi nukta characters to base + \u093C/\u0A3C
    # or map them directly so both NFC and NFD work identically.
    text = unicodedata.normalize("NFC", text)

    # --- TELUGU MAPPINGS ---
    vowels_te = {
        '\u0C05': 'a', '\u0C06': 'aa', '\u0C07': 'i', '\u0C08': 'ee', '\u0C09': 'u',
        '\u0C0A': 'oo', '\u0C0B': 'ru', '\u0C0C': 'lu', '\u0C0E': 'e', '\u0C0F': 'e',
        '\u0C10': 'ai', '\u0C12': 'o', '\u0C13': 'o', '\u0C14': 'au',
        '\u0C60': 'ruu', '\u0C61': 'luu',
    }
    matras_te = {
        '\u0C3E': 'aa', '\u0C3F': 'i', '\u0C40': 'ee', '\u0C41': 'u', '\u0C42': 'oo',
        '\u0C43': 'ru', '\u0C44': 'ruu', '\u0C46': 'e', '\u0C47': 'e', '\u0C48': 'ai',
        '\u0C4A': 'o', '\u0C4B': 'o', '\u0C4C': 'au', '\u0C62': 'lu', '\u0C63': 'luu',
    }
    consonants_te = {
        '\u0C15': 'k', '\u0C16': 'kh', '\u0C17': 'g', '\u0C18': 'gh', '\u0C19': 'ng',
        '\u0C1A': 'ch', '\u0C1B': 'chh', '\u0C1C': 'j', '\u0C1D': 'jh', '\u0C1E': 'ny',
        '\u0C1F': 't', '\u0C20': 'th', '\u0C21': 'd', '\u0C22': 'dh', '\u0C23': 'n',
        '\u0C24': 'th', '\u0C25': 'th', '\u0C26': 'd', '\u0C27': 'dh', '\u0C28': 'n',
        '\u0C2A': 'p', '\u0C2B': 'ph', '\u0C2C': 'b', '\u0C2D': 'bh', '\u0C2E': 'm',
        '\u0C2F': 'y', '\u0C30': 'r', '\u0C31': 'r', '\u0C32': 'l', '\u0C33': 'l',
        '\u0C34': 'zh', '\u0C35': 'v', '\u0C36': 'sh', '\u0C37': 'sh', '\u0C38': 's',
        '\u0C39': 'h', '\u0C58': 'ts', '\u0C59': 'dz',
    }

    # --- TAMIL MAPPINGS ---
    vowels_ta = {
        '\u0B85': 'a', '\u0B86': 'aa', '\u0B87': 'i', '\u0B88': 'ee', '\u0B89': 'u',
        '\u0B8A': 'oo', '\u0B8E': 'e', '\u0B8F': 'e', '\u0B90': 'ai', '\u0B92': 'o',
        '\u0B93': 'o', '\u0B94': 'au',
    }
    matras_ta = {
        '\u0BBE': 'aa', '\u0BBF': 'i', '\u0BC0': 'ee', '\u0BC1': 'u', '\u0BC2': 'oo',
        '\u0BC6': 'e', '\u0BC7': 'e', '\u0BC8': 'ai', '\u0BCA': 'o', '\u0BCB': 'o',
        '\u0BCC': 'au', '\u0BD7': 'au',
    }
    consonants_ta = {
        '\u0B95': 'k', '\u0B99': 'ng', '\u0B9A': 'ch', '\u0B9C': 'j', '\u0B9E': 'ny',
        '\u0B9F': 't', '\u0BA3': 'n', '\u0BA4': 'th', '\u0BA8': 'n', '\u0BA9': 'n',
        '\u0BAA': 'p', '\u0BAE': 'm', '\u0BAF': 'y', '\u0BB0': 'r', '\u0BB1': 'r',
        '\u0BB2': 'l', '\u0BB3': 'l', '\u0BB4': 'zh', '\u0BB5': 'v', '\u0BB6': 'sh',
        '\u0BB7': 'sh', '\u0BB8': 's', '\u0BB9': 'h',
    }

    # --- DEVANAGARI (HINDI) MAPPINGS ---
    vowels_hi = {
        '\u0904': 'a', '\u0905': 'a', '\u0906': 'aa', '\u0907': 'i', '\u0908': 'ee',
        '\u0909': 'u', '\u090A': 'oo', '\u090B': 'ri', '\u090C': 'li', '\u090D': 'e',
        '\u090E': 'e', '\u090F': 'e', '\u0910': 'ai', '\u0911': 'o', '\u0912': 'o',
        '\u0913': 'o', '\u0914': 'au', '\u0960': 'ri', '\u0961': 'li', '\u0972': 'e',
        '\u0973': 'o', '\u0974': 'oo', '\u0975': 'au', '\u0976': 'e', '\u0977': 'oo',
    }
    matras_hi = {
        '\u093A': 'e', '\u093B': 'o', '\u093E': 'aa', '\u093F': 'i', '\u0940': 'ee',
        '\u0941': 'u', '\u0942': 'oo', '\u0943': 'ri', '\u0944': 'ri', '\u0945': 'e',
        '\u0946': 'e', '\u0947': 'e', '\u0948': 'ai', '\u0949': 'o', '\u094A': 'o',
        '\u094B': 'o', '\u094C': 'au', '\u094E': 'e', '\u094F': 'aw',
    }
    consonants_hi = {
        '\u0915': 'k', '\u0916': 'kh', '\u0917': 'g', '\u0918': 'gh', '\u0919': 'ng',
        '\u091A': 'ch', '\u091B': 'chh', '\u091C': 'j', '\u091D': 'jh', '\u091E': 'ny',
        '\u091F': 't', '\u0920': 'th', '\u0921': 'd', '\u0922': 'dh', '\u0923': 'n',
        '\u0924': 't', '\u0925': 'th', '\u0926': 'd', '\u0927': 'dh', '\u0928': 'n',
        '\u0929': 'n', '\u092A': 'p', '\u092B': 'ph', '\u092C': 'b', '\u092D': 'bh',
        '\u092E': 'm', '\u092F': 'y', '\u0930': 'r', '\u0931': 'r', '\u0932': 'l',
        '\u0933': 'l', '\u0934': 'l', '\u0935': 'v', '\u0936': 'sh', '\u0937': 'sh',
        '\u0938': 's', '\u0939': 'h',
        # Precomposed Devanagari nukta & extended consonants
        '\u0958': 'q', '\u0959': 'kh', '\u095A': 'gh', '\u095B': 'z',
        '\u095C': 'd', '\u095D': 'dh', '\u095E': 'f', '\u095F': 'y',
        '\u0978': 'd', '\u0979': 'zh', '\u097A': 'y', '\u097B': 'g',
        '\u097C': 'j', '\u097E': 'd', '\u097F': 'b',
    }
    nukta_hi_overrides = {
        '\u0915': 'q', '\u0916': 'kh', '\u0917': 'gh', '\u091C': 'z',
        '\u0921': 'd', '\u0922': 'dh', '\u092B': 'f', '\u092F': 'y',
    }

    # --- KANNADA MAPPINGS ---
    vowels_kn = {
        '\u0C85': 'a', '\u0C86': 'aa', '\u0C87': 'i', '\u0C88': 'ee', '\u0C89': 'u',
        '\u0C8A': 'oo', '\u0C8B': 'ru', '\u0C8C': 'lu', '\u0C8E': 'e', '\u0C8F': 'e',
        '\u0C90': 'ai', '\u0C92': 'o', '\u0C93': 'o', '\u0C94': 'au',
        '\u0CE0': 'ruu', '\u0CE1': 'luu',
    }
    matras_kn = {
        '\u0CBE': 'aa', '\u0CBF': 'i', '\u0CC0': 'ee', '\u0CC1': 'u', '\u0CC2': 'oo',
        '\u0CC3': 'ru', '\u0CC4': 'ruu', '\u0CC6': 'e', '\u0CC7': 'e', '\u0CC8': 'ai',
        '\u0CCA': 'o', '\u0CCB': 'o', '\u0CCC': 'au',
    }
    consonants_kn = {
        '\u0C95': 'k', '\u0C96': 'kh', '\u0C97': 'g', '\u0C98': 'gh', '\u0C99': 'ng',
        '\u0C9A': 'ch', '\u0C9B': 'chh', '\u0C9C': 'j', '\u0C9D': 'jh', '\u0C9E': 'ny',
        '\u0C9F': 't', '\u0CA0': 'th', '\u0CA1': 'd', '\u0CA2': 'dh', '\u0CA3': 'n',
        '\u0CA4': 'th', '\u0CA5': 'th', '\u0CA6': 'd', '\u0CA7': 'dh', '\u0CA8': 'n',
        '\u0CAA': 'p', '\u0CAB': 'ph', '\u0CAC': 'b', '\u0CAD': 'bh', '\u0CAE': 'm',
        '\u0CAF': 'y', '\u0CB0': 'r', '\u0CB1': 'r', '\u0CB2': 'l', '\u0CB3': 'l',
        '\u0CB5': 'v', '\u0CB6': 'sh', '\u0CB7': 'sh', '\u0CB8': 's', '\u0CB9': 'h',
        '\u0CDE': 'zh',
    }

    # --- GURMUKHI (PUNJABI) MAPPINGS ---
    vowels_pa = {
        '\u0A05': 'a', '\u0A06': 'aa', '\u0A07': 'i', '\u0A08': 'ee', '\u0A09': 'u',
        '\u0A0A': 'oo', '\u0A0F': 'e', '\u0A10': 'ai', '\u0A13': 'o', '\u0A14': 'au',
        '\u0A72': 'i', '\u0A73': 'u',
    }
    matras_pa = {
        '\u0A3E': 'aa', '\u0A3F': 'i', '\u0A40': 'ee', '\u0A41': 'u', '\u0A42': 'oo',
        '\u0A47': 'e', '\u0A48': 'ai', '\u0A4B': 'o', '\u0A4C': 'au',
    }
    consonants_pa = {
        '\u0A15': 'k', '\u0A16': 'kh', '\u0A17': 'g', '\u0A18': 'gh', '\u0A19': 'ng',
        '\u0A1A': 'ch', '\u0A1B': 'chh', '\u0A1C': 'j', '\u0A1D': 'jh', '\u0A1E': 'ny',
        '\u0A1F': 't', '\u0A20': 'th', '\u0A21': 'd', '\u0A22': 'dh', '\u0A23': 'n',
        '\u0A24': 't', '\u0A25': 'th', '\u0A26': 'd', '\u0A27': 'dh', '\u0A28': 'n',
        '\u0A2A': 'p', '\u0A2B': 'ph', '\u0A2C': 'b', '\u0A2D': 'bh', '\u0A2E': 'm',
        '\u0A2F': 'y', '\u0A30': 'r', '\u0A32': 'l', '\u0A33': 'l', '\u0A35': 'v',
        '\u0A36': 'sh', '\u0A38': 's', '\u0A39': 'h',
        '\u0A59': 'kh', '\u0A5A': 'gh', '\u0A5B': 'z', '\u0A5C': 'r', '\u0A5E': 'f',
    }
    nukta_pa_overrides = {
        '\u0A16': 'kh', '\u0A17': 'gh', '\u0A1C': 'z', '\u0A2B': 'f', '\u0A32': 'l', '\u0A38': 'sh',
    }

    # --- MALAYALAM MAPPINGS ---
    vowels_ml = {
        '\u0D05': 'a', '\u0D06': 'aa', '\u0D07': 'i', '\u0D08': 'ee', '\u0D09': 'u',
        '\u0D0A': 'oo', '\u0D0B': 'ru', '\u0D0C': 'lu', '\u0D0E': 'e', '\u0D0F': 'e',
        '\u0D10': 'ai', '\u0D12': 'o', '\u0D13': 'o', '\u0D14': 'au',
        '\u0D60': 'ruu', '\u0D61': 'luu',
    }
    matras_ml = {
        '\u0D3E': 'aa', '\u0D3F': 'i', '\u0D40': 'ee', '\u0D41': 'u', '\u0D42': 'oo',
        '\u0D43': 'ru', '\u0D44': 'ruu', '\u0D46': 'e', '\u0D47': 'e', '\u0D48': 'ai',
        '\u0D4A': 'o', '\u0D4B': 'o', '\u0D4C': 'au', '\u0D57': 'au',
    }
    consonants_ml = {
        '\u0D15': 'k', '\u0D16': 'kh', '\u0D17': 'g', '\u0D18': 'gh', '\u0D19': 'ng',
        '\u0D1A': 'ch', '\u0D1B': 'chh', '\u0D1C': 'j', '\u0D1D': 'jh', '\u0D1E': 'ny',
        '\u0D1F': 't', '\u0D20': 'th', '\u0D21': 'd', '\u0D22': 'dh', '\u0D23': 'n',
        '\u0D24': 'th', '\u0D25': 'th', '\u0D26': 'd', '\u0D27': 'dh', '\u0D28': 'n',
        '\u0D29': 'n', '\u0D2A': 'p', '\u0D2B': 'ph', '\u0D2C': 'b', '\u0D2D': 'bh',
        '\u0D2E': 'm', '\u0D2F': 'y', '\u0D30': 'r', '\u0D31': 'r', '\u0D32': 'l',
        '\u0D33': 'l', '\u0D34': 'zh', '\u0D35': 'v', '\u0D36': 'sh', '\u0D37': 'sh',
        '\u0D38': 's', '\u0D39': 'h', '\u0D3A': 't',
        # Chillu consonants
        '\u0D54': 'm', '\u0D55': 'y', '\u0D56': 'zh',
        '\u0D7A': 'n', '\u0D7B': 'n', '\u0D7C': 'r', '\u0D7D': 'l', '\u0D7E': 'l', '\u0D7F': 'k',
    }

    all_vowels = {**vowels_te, **vowels_ta, **vowels_hi, **vowels_kn, **vowels_pa, **vowels_ml}
    all_matras = {**matras_te, **matras_ta, **matras_hi, **matras_kn, **matras_pa, **matras_ml}
    all_consonants = {**consonants_te, **consonants_ta, **consonants_hi, **consonants_kn, **consonants_pa, **consonants_ml}
    nukta_overrides = {**nukta_hi_overrides, **nukta_pa_overrides}

    viramas = {'\u0C4D', '\u0BCD', '\u094D', '\u0CCD', '\u0A4D', '\u0D4D'}
    nuktas = {'\u093C', '\u0A3C'}
    anusvaras = {'\u0C00', '\u0C02', '\u0B82', '\u0902', '\u0C82', '\u0D02', '\u0A01', '\u0A02', '\u0A70', '\u0901', '\u0C01', '\u0D00', '\u0D01'}
    visargas = {'\u0C03', '\u0B83', '\u0903', '\u0C83', '\u0D03', '\u0A03'}
    ignorable_marks = {'\u200B', '\u200C', '\u200D', '\uFEFF', '\u093C', '\u0A3C', '\u093D', '\u0C3D', '\u0CBD', '\u0D3D', '\u0951', '\u0952'}
    special_symbols = {
        '\u0964': '.', '\u0965': '.', '\u0970': '.', '\u0950': 'Om', '\u0D4E': 'r', '\u0A74': 'Ik Onkar',
    }
    for base in (0x0966, 0x0A66, 0x0B66, 0x0BE6, 0x0C66, 0x0CE6, 0x0D66):
        for digit in range(10):
            special_symbols[chr(base + digit)] = str(digit)

    n = len(text)
    res = []
    i = 0
    while i < n:
        ch = text[i]
        if ch in ignorable_marks:
            i += 1
            continue

        # Gurmukhi Addak (\u0A71) doubles the following consonant sound
        if ch == '\u0A71':
            if i + 1 < n and text[i + 1] in all_consonants:
                c_next = all_consonants[text[i + 1]]
                res.append(c_next[0])
            i += 1
            continue

        if ch in all_vowels:
            # Handle decomposed Tamil 'ஒள' (\u0B92\u0BD7) -> 'au'
            if ch == '\u0B92' and i + 1 < n and text[i + 1] == '\u0BD7':
                res.append('au')
                i += 2
            else:
                res.append(all_vowels[ch])
                i += 1
        elif ch in all_consonants:
            c = all_consonants[ch]
            step = 1
            if i + step < n and text[i + step] in nuktas:
                c = nukta_overrides.get(ch, c)
                step += 1

            if i + step < n:
                nxt = text[i + step]
                if nxt in viramas:
                    res.append(c)
                    i += step + 1
                elif nxt in all_matras:
                    res.append(c + all_matras[nxt])
                    i += step + 1
                else:
                    res.append(c + 'a')
                    i += step
            else:
                res.append(c + 'a')
                i += step
        elif ch in all_matras:
            res.append(all_matras[ch])
            i += 1
        elif ch in special_symbols:
            res.append(special_symbols[ch])
            i += 1
        elif ch in anusvaras:
            # Smart nasalization: 'n' before dental/alveolar/palatal/velar, 'm' elsewhere
            following_consonant = ''
            for j in range(i + 1, min(i + 4, n)):
                if text[j] in all_consonants:
                    following_consonant = all_consonants[text[j]]
                    break
                elif text[j] in [' ', '\n', ',', '.', '!', '?', '-', '"', "'"]:
                    break

            if following_consonant in ['t', 'th', 'd', 'dh', 'n', 'ch', 'chh', 'j', 'jh', 's', 'sh', 'k', 'g', 'z']:
                res.append('n')
            else:
                res.append('m')
            i += 1
        elif ch in visargas:
            # Tamil Aytham + Pa ('ஃப') represents 'f'
            if ch == '\u0B83' and i + 1 < n and text[i + 1] == '\u0BAA':
                res.append('f')
                i += 1
            else:
                res.append('h')
                i += 1
        elif ch in viramas:
            i += 1
        elif '\u0900' <= ch <= '\u0D7F':
            # Never leak unmapped Indic Unicode combining signs/marks into Romanized output
            i += 1
        else:
            res.append(ch)
            i += 1

    out = ''.join(res)
    # Polish formatting
    out = re.sub(r'chch', 'ch', out)
    out = re.sub(r'thth', 'tth', out)

    # Capitalize first character of each line
    lines = out.split('\n')
    formatted = []
    for l in lines:
        stripped = l.strip()
        if stripped:
            first_letter_idx = None
            for idx, c in enumerate(stripped):
                if c.isalpha():
                    first_letter_idx = idx
                    break
            if first_letter_idx is not None:
                stripped = (
                    stripped[:first_letter_idx]
                    + stripped[first_letter_idx].upper()
                    + stripped[first_letter_idx+1:]
                )
        formatted.append(stripped)

    return '\n'.join(formatted)
