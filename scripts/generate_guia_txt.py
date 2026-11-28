import re, unicodedata

NOISE = {"hd", "sd", "fhd", "uhd", "4k", "br"}
PREFIXO_PAIS = re.compile(r"^[A-Z]{2}\s*[-|]\s*")

def normalise(text):
    text = PREFIXO_PAIS.sub("", text)
    norm = unicodedata.normalize("NFD", text)
    limpo = []
    for ch in norm:
        if unicodedata.category(ch) == "Mn":
            continue
        c = ch.lower()
        if ('a' <= c <= 'z') or ('0' <= c <= '9'):
            limpo.append(c)
        else:
            limpo.append(' ')
    tokens = [t for t in "".join(limpo).split(' ') if t]
    while len(tokens) > 1 and tokens[-1] in NOISE:
        tokens.pop()
    return " ".join(tokens)

with open(r"C:\Users\elson\antigravity\TV-Filmes\repo_github\catalogo.txt", "r", encoding="utf-8") as f:
    cat_lines = f.read().splitlines()

channels = []
for line in cat_lines:
    if line.startswith("canal:"):
        channels.append(line.split(":", 1)[1].strip())

print(f"Total channels in catalogo: {len(channels)}")

# Group regional channels to base channel
aliases = []

for c in channels:
    norm = normalise(c)
    if norm.startswith("globo ") and norm != "globo":
        aliases.append((norm, "globo sp"))
    elif norm.startswith("sbt ") and norm != "sbt":
        aliases.append((norm, "sbt"))
    elif norm.startswith("record ") and norm != "record":
        aliases.append((norm, "record"))
    elif norm.startswith("band ") and norm != "band":
        aliases.append((norm, "band"))
    elif norm.startswith("premiere ") and norm != "premiere":
        # premiere 2 -> premiere 2, etc.
        pass
    elif "futura" in norm:
        aliases.append((norm, "canal futura"))
    elif "cultura" in norm:
        aliases.append((norm, "tv cultura"))

print(f"Generated {len(aliases)} aliases")

# Build guia.txt
guia_lines = [
    "# Tabelas do guia de programacao do TV & Filmes",
    "# Formato: [tipo]<TAB>[chave]<TAB>[valor]",
    "",
    "# Feeds XMLTV oficiais de alta disponibilidade",
    "feed\t-\thttps://www.open-epg.com/files/brazil3.xml",
    "feed\t-\thttps://iptv-epg.org/files/epg-br.xml",
    "",
    "# Feed Pluto TV",
    "pluto\t-\thttps://raw.githubusercontent.com/matthuisman/i.mjh.nz/master/PlutoTV/br.xml",
    "",
    "# Apelidos para emissoras regionais e variantes casarem com os feeds nacionais",
]

# Dedup aliases
seen = set()
for a_from, a_to in aliases:
    if a_from not in seen and a_from != a_to:
        seen.add(a_from)
        guia_lines.append(f"alias\t{a_from}\t{a_to}")

# Common TV channel aliases
extra_aliases = [
    ("globo", "globo sp"),
    ("tv globo", "globo sp"),
    ("rede globo", "globo sp"),
    ("canal futura", "futura"),
    ("futura", "canal futura"),
    ("tve bahia", "tv brasil"),
    ("tv cultura", "cultura"),
    ("cultura", "tv cultura"),
    ("sportv 1", "sportv"),
    ("sportv", "sportv"),
    ("sportv 2", "sportv2"),
    ("sportv 3", "sportv3"),
    ("espn 1", "espn"),
    ("espn brasil", "espn"),
    ("espn 2", "espn 2"),
    ("espn 3", "espn 3"),
    ("espn 4", "espn 4"),
    ("espn 5", "espn 5"),
    ("espn 6", "espn 6"),
    ("telecine premium", "telecine premium"),
    ("telecine action", "telecine action"),
    ("telecine touch", "telecine touch"),
    ("telecine pipoca", "telecine pipoca"),
    ("telecine fun", "telecine fun"),
    ("telecine cult", "telecine cult"),
    ("hbo 1", "hbo"),
    ("hbo 2", "hbo 2"),
    ("hbo plus", "hbo plus"),
    ("hbo signature", "hbo signature"),
    ("hbo family", "hbo family"),
    ("hbo mundi", "hbo mundi"),
    ("hbo pop", "hbo pop"),
    ("hbo xtreme", "hbo xtreme"),
    ("warner channel", "warner"),
    ("warner tv", "warner"),
    ("universal channel", "universal tv"),
    ("universal", "universal tv"),
    ("sony channel", "sony"),
    ("sony tv", "sony"),
    ("axn", "axn"),
    ("a e", "a e"),
    ("history channel", "history"),
    ("history 2", "history 2"),
    ("discovery channel", "discovery"),
    ("discovery kids", "discovery kids"),
    ("cartoon network", "cartoon network"),
    ("megapix", "megapix"),
    ("space", "space"),
    ("tnt", "tnt"),
    ("tnt series", "tnt series"),
    ("tnt novelas", "tnt novelas"),
    ("combate", "combate"),
    ("premiere clubess", "premiere"),
    ("premiere 1", "premiere"),
    ("premiere 2", "premiere 2"),
    ("premiere 3", "premiere 3"),
    ("premiere 4", "premiere 4"),
    ("premiere 5", "premiere 5"),
    ("premiere 6", "premiere 6"),
    ("premiere 7", "premiere 7"),
    ("premiere 8", "premiere 8"),
]

for a_from, a_to in extra_aliases:
    if a_from not in seen:
        seen.add(a_from)
        guia_lines.append(f"alias\t{a_from}\t{a_to}")

guia_text = "\n".join(guia_lines) + "\n"

output_path = r"C:\Users\elson\antigravity\TV-Filmes\repo_github\guia.txt"
with open(output_path, "w", encoding="utf-8") as f:
    f.write(guia_text)

print(f"Created {output_path} with {len(guia_lines)} lines")
