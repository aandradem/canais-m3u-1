#!/usr/bin/env python3
"""
Gera o catálogo VOD fatiado (pasta vod/) a partir de vod.m3u no formato exato
lido pelo app TV & Filmes (Vod.kt, Generos.kt, Destaques.kt).

Recursos:
- Separa Filmes e Séries/Animes/Doramas (com temporadas e episódios).
- Prioriza sempre Dublado (PT-BR) e ordena servidores por latência (amostragem HTTP).
- Extrai capas TMDB e gêneros para fichas.txt (sem precisar consultar API na TV Box).
- Monta fileiras de destaques em destaques.txt (Em Alta, Lançamentos, Séries, Ação, Comédia, Terror, Animes).
- Compacta prefixos de URLs repetidos via linhas `base:` em indice.txt para arquivos ultraleves.
"""

import os
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VOD_M3U = os.path.join(REPO_DIR, "vod.m3u")
VOD_DIR = os.path.join(REPO_DIR, "vod")
CAPA_BASE = "https://image.tmdb.org/t/p/w342"

RE_ATTR = re.compile(r'([a-zA-Z0-9_-]+)="([^"]*)"')
RE_SE = re.compile(
    r'^(.*?)\s*(?:\((Dublado|Legendado)[^)]*\))?\s*S(\d{1,2})\s*E(\d{1,3})\b',
    re.IGNORECASE,
)
RE_ANO = re.compile(r'\s*\((\d{4})\)\s*$')
RE_TMDB_ID = re.compile(r'[?&]id=(\d+)')
RE_VERSAO_DISPLAY = re.compile(r'\((Dublado|Legendado)[^)]*\)', re.IGNORECASE)
RE_PREFIXO_ARTIGO = re.compile(r'^(?:O |A |Os |As |The )')

SERIES_POR_PEDACO = 35


def normalizar_chave(texto: str) -> str:
    s = unicodedata.normalize("NFD", texto)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def gaveta_letra(titulo: str) -> str:
    sem_ano = RE_ANO.sub("", titulo).strip()
    limpo = RE_PREFIXO_ARTIGO.sub("", sem_ano).strip()
    if not limpo:
        return "#"
    c = limpo[0].upper()
    return c if "A" <= c <= "Z" else "#"


def limpar_poster(logo: str) -> str:
    logo = (logo or "").strip()
    if not logo:
        return ""
    if logo.startswith(CAPA_BASE):
        return logo[len(CAPA_BASE):]
    return logo


def extrair_genero(grupo: str) -> str:
    g = (grupo or "").strip()
    if not g:
        return ""
    if g.startswith("Filmes - "):
        sub = g[len("Filmes - "):].strip()
        if sub in ("Geral", "Em Alta", "Tv", "TV") or sub.startswith("Lançamentos"):
            return ""
        return sub
    if "Anime" in g:
        return "Animes"
    if "Dorama" in g:
        return "Doramas"
    if "Série" in g or "Serie" in g:
        return "Séries"
    return ""


def testar_host_latencia(amostra_url: str, timeout: float = 4.0) -> float:
    parsed = urllib.parse.urlsplit(amostra_url)
    origin = f"{parsed.scheme}://{parsed.netloc}/"
    headers = {
        "User-Agent": "Mozilla/5.0 (Linux; Android 13; TV) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Referer": origin,
        "Range": "bytes=0-1023",
    }
    inicio = time.monotonic()
    try:
        req = urllib.request.Request(amostra_url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status < 500:
                return (time.monotonic() - inicio) * 1000.0
    except urllib.error.HTTPError as e:
        # 403/405/416 ainda provam que o servidor HTTP está vivo e respondendo
        if e.code in (401, 403, 405, 416):
            return (time.monotonic() - inicio) * 1000.0
    except Exception:
        pass
    # Fallback HEAD simples
    inicio = time.monotonic()
    try:
        req = urllib.request.Request(amostra_url, method="HEAD", headers={"User-Agent": headers["User-Agent"]})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status < 500:
                return (time.monotonic() - inicio) * 1000.0
    except Exception:
        pass
    return 99999.0


def medir_hosts(amostras_por_host: dict[str, str], pular_teste: bool = False) -> dict[str, float]:
    if pular_teste or not amostras_por_host:
        return {h: 500.0 for h in amostras_por_host}
    print(f"Medindo latência de {len(amostras_por_host)} servidores VOD...")
    resultados = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = {pool.submit(testar_host_latencia, url): host for host, url in amostras_por_host.items()}
        for fut, host in futs.items():
            lat = fut.result()
            resultados[host] = lat
            status = f"{lat:.0f} ms" if lat < 90000 else "lento/timeout"
            print(f"  [VOD] {host}: {status}")
    return resultados


def prefixo_url(url: str) -> tuple[str, str]:
    """Divide uma URL em (prefixo_reutilizavel, resto) para compactação `base:`."""
    if "?" in url:
        return ("", url)
    idx = url.rfind("/")
    if idx > 10:
        return (url[: idx + 1], url[idx + 1 :])
    return ("", url)


def compactar_url(url: str, mapa_bases: dict[str, int]) -> str:
    pref, resto = prefixo_url(url)
    if pref and pref in mapa_bases and resto and "," not in resto:
        idx = mapa_bases[pref]
        if resto.endswith(".mp4") and resto.count(".") == 1:
            resto = resto[:-4]
        return f"{idx}:{resto}"
    return url


def sincronizar_vod_oficial(out_dir: str = VOD_DIR) -> bool:
    """Sincroniza o catálogo VOD oficial fatiado de https://filmes-saimo.pages.dev/ (com CDN nixplay.lat em 1º lugar)."""
    base_url = "https://filmes-saimo.pages.dev/"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

    def _fetch(fname: str) -> bytes:
        url = base_url + urllib.parse.quote(fname)
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.read()

    try:
        indice_bytes = _fetch("indice.txt")
        indice_txt = indice_bytes.decode("utf-8", errors="ignore")
        if "base:" not in indice_txt:
            return False
    except Exception as e:
        print(f"Aviso ao consultar {base_url}indice.txt: {e}")
        return False

    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "indice.txt"), "wb") as f:
        f.write(indice_bytes)

    arquivos_base = ["destaques.txt", "fichas.txt", "busca.txt"]
    series_indices = []
    for line in indice_txt.splitlines():
        line = line.strip()
        if not line or line.startswith("base:"):
            continue
        parts = line.split("\t")
        if len(parts) >= 3:
            letra = parts[0]
            if int(parts[1]) > 0:
                arquivos_base.append(f"filmes-{letra}.txt")
            if int(parts[2]) > 0:
                series_indices.append(f"series-{letra}.txt")

    def _baixar_salvar(fname: str) -> bool:
        try:
            dados = _fetch(fname)
            with open(os.path.join(out_dir, fname), "wb") as f:
                f.write(dados)
            return True
        except Exception:
            return False

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(_baixar_salvar, arquivos_base + series_indices))

    pedacos_series = []
    for s_idx in series_indices:
        caminho_s = os.path.join(out_dir, s_idx)
        if not os.path.exists(caminho_s):
            continue
        letra = s_idx.split("-")[1].split(".")[0]
        chunks = set()
        with open(caminho_s, "r", encoding="utf-8", errors="ignore") as f:
            for l in f:
                cols = l.rstrip("\r\n").split("\t")
                if len(cols) >= 3 and cols[2].isdigit():
                    chunks.add(int(cols[2]))
        for c in sorted(chunks):
            pedacos_series.append(f"series-{letra}-{c}.txt")

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(_baixar_salvar, pedacos_series))

    print(f"Catálogo VOD oficial sincronizado com sucesso ({1 + len(arquivos_base) + len(series_indices) + len(pedacos_series)} arquivos).")
    try:
        fundir_servidores_filmes_usuario(out_dir)
    except Exception as e:
        print(f"Aviso ao fundir servidores de filmes do usuário: {e}")
    return True


def fundir_servidores_filmes_usuario(out_dir: str = VOD_DIR):
    """Funde automaticamente os servidores de filmes ativos das listas do usuário (data/listas_extras.txt e vod.m3u) no catálogo vod/."""
    import json
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    capa_base_600 = "https://image.tmdb.org/t/p/w600_and_h900_bestv2"

    indice_path = os.path.join(out_dir, "indice.txt")
    if not os.path.exists(indice_path):
        return
    with open(indice_path, "r", encoding="utf-8", errors="ignore") as f:
        indice_lines = f.read().splitlines()

    bases = []
    letter_counts = {}
    for line in indice_lines:
        if line.startswith("base:"):
            parts = line[5:].strip().split(" ", 1)
            if len(parts) == 2:
                bases.append(parts[1].strip())
        elif line.strip():
            cols = line.split("\t")
            if len(cols) >= 3:
                letter_counts[cols[0]] = [int(cols[1]), int(cols[2]), int(cols[3]) if len(cols) > 3 else 0]

    # Descobre contas Xtream ativas em data/listas_extras.txt
    xtream_accounts = []
    extras_path = os.path.join(REPO_DIR, "data", "listas_extras.txt")
    if os.path.exists(extras_path):
        with open(extras_path, "r", encoding="utf-8", errors="ignore") as f:
            for l in f:
                s = l.strip()
                if not s or s.startswith("#"):
                    continue
                m = re.match(r"^(https?://[^/]+)/get\.php\?username=([^&]+)&password=([^&]+)", s)
                if m:
                    xtream_accounts.append((m.group(1), m.group(2), m.group(3)))

    user_movie_bases = [f"{b}/movie/{u}/{p}/" for b, u, p in xtream_accounts] + [
        "http://dbonline.tech-cdn.top:80/movie/ke-vin-0928392083/PZjF6XATTZ/",
        "http://aponteiecair.lat:80/movie/65689527/29278256/",
        "http://telaplay93.top:80/movie/LuizDavi@/fBkvnKe5Mq/",
    ]
    for ub in user_movie_bases:
        if ub not in bases:
            bases.append(ub)
    base_to_idx = {b: i for i, b in enumerate(bases)}

    working_hosts = {
        "4t75eg.cloud",
        "dbonline.tech-cdn.top:80",
        "dbonline.tech-cdn.top",
        "aponteiecair.lat:80",
        "aponteiecair.lat",
        "telaplay93.top:80",
        "telaplay93.top",
        "embedplayer2.xyz",
        "fenixflix.fenixhub.online",
        "husky-denny-fenixflixaddon-ec8e842b.koyeb.app",
        "cdn.vdcdpstop.lat",
        "apiflix.duckdns.org",
        "hd5.oneplayer.site",
        "awnagk.gviudclrb.com",
    }

    re_tags_bracket = re.compile(r"\s*\[[^\]]*\]")
    re_versao = re.compile(r"\s*[\(\[]\s*(?:Dublado|Legendado|LEG|DUB|Dual|Nacional|4K|FHD|HD|UHD|CAM|CINE|Opção\s*\d*)[^\)\]]*[\)\]]", re.IGNORECASE)
    re_adult = re.compile(r"\b(?:XXX|\+18|ADULTO|PORN|SEXO|EROTICO|PLAYBOY|SEXY HOT|BRAZZERS|ONLYFANS)\b", re.IGNORECASE)

    def _clean_t(t: str) -> str:
        s = re_tags_bracket.sub("", t)
        s = re_versao.sub("", s).strip()
        s = re.sub(r"^\s*\d+\s*[-–.]\s*", "", s).strip()
        return re.sub(r"\s+", " ", s)

    def _norm_t(t: str) -> str:
        return normalizar_chave(_clean_t(t))

    def _norm_ny(t: str) -> str:
        return normalizar_chave(RE_ANO.sub("", _clean_t(t)).strip())

    def _compact(url: str) -> str:
        for b, idx in base_to_idx.items():
            if url.startswith(b):
                rest = url[len(b):]
                if "," not in rest and rest:
                    if rest.endswith(".mp4") and rest.count(".") == 1:
                        rest = rest[:-4]
                    return f"{idx}:{rest}"
        return url

    def _rank(src: str) -> int:
        if src.startswith(("18:", "19:")) or "nixplay.lat" in src:
            return 0
        if src.startswith("20:"):
            return 1
        if src.startswith("21:"):
            return 2
        if src.startswith(("23:", "24:")) or any(h in src for h in ("embedplayer2", "fenixhub", "vdcdpstop", "koyeb.app", "apiflix")):
            return 3
        if src.startswith("22:") or "dbonline.tech-cdn.top" in src:
            return 4
        if "/api/stream" in src:
            return 5
        return 4

    letters = ["#"] + [chr(c) for c in range(ord("A"), ord("Z") + 1)]
    movies_by_letter = defaultdict(dict)
    norm_to_can = {}
    norm_ny_to_can = {}

    for letra in letters:
        fpath = os.path.join(out_dir, f"filmes-{letra}.txt")
        if not os.path.exists(fpath):
            continue
        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                cols = line.split("\t")
                if len(cols) < 2:
                    continue
                tit = cols[0].strip()
                entry = {"dub": [], "leg": []}
                for c in cols[1:]:
                    if c.startswith("dub="):
                        for x in c[4:].split(","):
                            if x:
                                cx = _compact(x)
                                if cx not in entry["dub"]:
                                    entry["dub"].append(cx)
                    elif c.startswith("leg="):
                        for x in c[4:].split(","):
                            if x:
                                cx = _compact(x)
                                if cx not in entry["leg"]:
                                    entry["leg"].append(cx)
                movies_by_letter[letra][tit] = entry
                nt = _norm_t(tit)
                nt_ny = _norm_ny(tit)
                norm_to_can[nt] = (letra, tit)
                if nt_ny not in norm_ny_to_can:
                    norm_ny_to_can[nt_ny] = (letra, tit)

    extra_posters = {}
    merged_cnt = 0
    new_cnt = 0

    def _add(raw_title: str, url: str, versao: str = "dub", poster: str = "", year: str = ""):
        nonlocal merged_cnt, new_cnt
        if re_adult.search(raw_title):
            return
        ct = _clean_t(raw_title)
        if not ct or len(ct) < 2:
            return
        if year and not RE_ANO.search(ct) and year.isdigit() and 1920 <= int(year) <= 2027:
            ct_y = f"{ct} ({year})"
        else:
            ct_y = ct
        comp = _compact(url)
        nt = _norm_t(ct_y)
        nt_ny = _norm_ny(ct_y)
        target = norm_to_can.get(nt) or norm_ny_to_can.get(nt_ny)
        if target:
            letra, can_tit = target
            entry = movies_by_letter[letra][can_tit]
            if comp not in entry[versao]:
                entry[versao].append(comp)
                merged_cnt += 1
            if poster and can_tit not in extra_posters:
                extra_posters[can_tit] = poster
        else:
            letra = gaveta_letra(ct_y)
            entry = {"dub": [], "leg": []}
            entry[versao].append(comp)
            movies_by_letter[letra][ct_y] = entry
            norm_to_can[nt] = (letra, ct_y)
            if nt_ny not in norm_ny_to_can:
                norm_ny_to_can[nt_ny] = (letra, ct_y)
            if poster:
                extra_posters[ct_y] = poster
            new_cnt += 1

    for base_x, user_x, pwd_x in xtream_accounts:
        api_url = f"{base_x}/player_api.php?username={user_x}&password={pwd_x}&action=get_vod_streams"
        try:
            req = urllib.request.Request(api_url, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as r:
                vods = json.loads(r.read().decode("utf-8", errors="ignore"))
            for v in vods:
                name = (v.get("name") or v.get("title") or "").strip()
                sid = v.get("stream_id")
                if not name or not sid:
                    continue
                ext = (v.get("container_extension") or "mp4").strip()
                year = str(v.get("year") or "").strip()
                versao = "leg" if re.search(r"\[leg\]|\(leg\)|\b(?:leg|legendado)\b", name, re.I) else "dub"
                icon = (v.get("stream_icon") or "").strip()
                if icon.startswith(CAPA_BASE):
                    icon = icon[len(CAPA_BASE):]
                elif icon.startswith(capa_base_600):
                    icon = icon[len(capa_base_600):]
                _add(name, f"{base_x}/movie/{user_x}/{pwd_x}/{sid}.{ext}", versao, icon, year)
        except Exception as e:
            print(f"Aviso Xtream VOD ({user_x}): {e}")

    if os.path.exists(VOD_M3U):
        extinf = None
        with open(VOD_M3U, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                if line.startswith("#EXTINF"):
                    extinf = line
                elif line.startswith("http") and extinf:
                    url = line
                    curr_ext = extinf
                    extinf = None
                    if "/api/stream" in url or "/series/" in url:
                        continue
                    try:
                        host = urllib.parse.urlsplit(url).netloc.lower()
                    except Exception:
                        continue
                    if host not in working_hosts:
                        continue
                    attrs = dict(RE_ATTR.findall(curr_ext))
                    display = curr_ext.rsplit(",", 1)[-1].strip() if "," in curr_ext else ""
                    tvg_name = (attrs.get("tvg-name") or display).strip()
                    if RE_SE.search(tvg_name) or RE_SE.search(display):
                        continue
                    grupo = (attrs.get("group-title") or "").strip()
                    versao = "leg" if ("legendad" in display.lower() or "legendad" in grupo.lower()) else "dub"
                    logo = limpar_poster(attrs.get("tvg-logo") or "")
                    _add(tvg_name, url, versao, logo)

    for letra in letters:
        fmap = movies_by_letter.get(letra, {})
        sorted_titles = sorted(fmap.keys(), key=lambda x: _norm_t(x))
        out_lines = []
        for tit in sorted_titles:
            entry = fmap[tit]
            parts = [tit]
            if entry["dub"]:
                parts.append("dub=" + ",".join(sorted(entry["dub"], key=_rank)))
            if entry["leg"]:
                parts.append("leg=" + ",".join(sorted(entry["leg"], key=_rank)))
            if len(parts) > 1:
                out_lines.append("\t".join(parts))
        with open(os.path.join(out_dir, f"filmes-{letra}.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(out_lines) + "\n")
        prev = letter_counts.get(letra, [0, 0, 0])
        letter_counts[letra] = [len(out_lines), prev[1], prev[2]]

    indice_out = [f"base: {i} {b}" for i, b in enumerate(bases)]
    for letra in letters:
        if letra in letter_counts:
            fc, sc, rc = letter_counts[letra]
            indice_out.append(f"{letra}\t{fc}\t{sc}\t{rc}")
    with open(indice_path, "w", encoding="utf-8") as f:
        f.write("\n".join(indice_out) + "\n")

    busca_path = os.path.join(out_dir, "busca.txt")
    if os.path.exists(busca_path):
        existing_busca = set()
        busca_lines = []
        with open(busca_path, "r", encoding="utf-8", errors="ignore") as f:
            for l in f:
                s = l.strip()
                if s:
                    busca_lines.append(s)
                    existing_busca.add(s.split("\t")[0])
        for letra in letters:
            for tit in movies_by_letter.get(letra, {}):
                if tit not in existing_busca:
                    busca_lines.append(f"{tit}\tf\t{letra}")
                    existing_busca.add(tit)
        with open(busca_path, "w", encoding="utf-8") as f:
            f.write("\n".join(busca_lines) + "\n")

    fichas_path = os.path.join(out_dir, "fichas.txt")
    if os.path.exists(fichas_path):
        existing_fichas = set()
        fichas_lines = []
        with open(fichas_path, "r", encoding="utf-8", errors="ignore") as f:
            for l in f:
                s = l.rstrip("\r\n")
                if s:
                    fichas_lines.append(s)
                    existing_fichas.add(s.split("\t")[0].lower())
        for tit, poster in extra_posters.items():
            if not poster:
                continue
            t_ny = RE_ANO.sub("", tit).strip()
            if t_ny.lower() not in existing_fichas:
                fichas_lines.append(f"{t_ny}\t{poster}\t\t")
                existing_fichas.add(t_ny.lower())
        with open(fichas_path, "w", encoding="utf-8") as f:
            f.write("\n".join(fichas_lines) + "\n")

    print(f"Fusão automática de filmes concluída: +{merged_cnt} fontes extras, +{new_cnt} filmes novos.")


def gerar_vod_fatiado(m3u_path: str = VOD_M3U, out_dir: str = VOD_DIR, testar_velocidade: bool = True):
    if sincronizar_vod_oficial(out_dir):
        return
    if not os.path.exists(m3u_path):
        print(f"Aviso: {m3u_path} não encontrado; pulando geração VOD fatiado.")
        return

    t0 = time.monotonic()
    print(f"Lendo {m3u_path}...")

    # filmes[titulo] = {"dub": [], "leg": [], "poster": "", "tmdb": 0, "generos": set(), "grupos": set()}
    filmes = {}
    # series[(titulo, ano)] = {"eps": {(temp, ep, versao): []}, "poster": "", "tmdb": 0, "generos": set(), "grupos": set()}
    series = {}
    amostras_host = {}
    contagem_prefixos = Counter()

    extinf_atual = None
    with open(m3u_path, "r", encoding="utf-8", errors="ignore") as f:
        for linha in f:
            linha = linha.strip()
            if not linha:
                continue
            if linha.startswith("#EXTINF"):
                extinf_atual = linha
                continue
            if linha.startswith("#"):
                continue
            if not extinf_atual:
                continue

            url = linha
            attrs = dict(RE_ATTR.findall(extinf_atual))
            display = extinf_atual.rsplit(",", 1)[-1].strip() if "," in extinf_atual else ""
            extinf_atual = None

            if not (url.startswith("http://") or url.startswith("https://")):
                continue

            # Registra host para benchmark e prefixo para compactação
            try:
                host = urllib.parse.urlsplit(url).netloc.lower()
                if host and host not in amostras_host:
                    amostras_host[host] = url
            except Exception:
                host = ""

            pref, _ = prefixo_url(url)
            if pref:
                contagem_prefixos[pref] += 1

            tvg_name = (attrs.get("tvg-name") or display).strip()
            grupo = (attrs.get("group-title") or "").strip()
            poster = limpar_poster(attrs.get("tvg-logo") or "")
            m_id = RE_TMDB_ID.search(url)
            tmdb_id = int(m_id.group(1)) if m_id else 0

            # Determina versão (dub vs leg)
            versao = "dub"
            if "versao=leg" in url.lower() or "legendad" in display.lower() or "legendad" in grupo.lower():
                versao = "leg"

            # Verifica se é episódio de série/anime/dorama
            m_se = RE_SE.match(tvg_name) or RE_SE.match(display)
            if m_se:
                nome_bruto = m_se.group(1).strip()
                if m_se.group(2):
                    versao = "leg" if m_se.group(2).lower().startswith("leg") else "dub"
                temp = int(m_se.group(3))
                ep = int(m_se.group(4))

                m_ano = RE_ANO.search(nome_bruto)
                ano = m_ano.group(1) if m_ano else ""
                titulo = RE_ANO.sub("", nome_bruto).strip()
                if not titulo:
                    continue

                chave = (titulo, ano)
                reg = series.get(chave)
                if reg is None:
                    reg = {"eps": defaultdict(list), "poster": "", "tmdb": 0, "generos": set(), "grupos": set()}
                    series[chave] = reg
                if poster and not reg["poster"]:
                    reg["poster"] = poster
                if tmdb_id and not reg["tmdb"]:
                    reg["tmdb"] = tmdb_id
                gen = extrair_genero(grupo)
                if gen:
                    reg["generos"].add(gen)
                if grupo:
                    reg["grupos"].add(grupo)
                lista_u = reg["eps"][(temp, ep, versao)]
                if url not in lista_u:
                    lista_u.append(url)
            else:
                # Filme
                titulo = RE_VERSAO_DISPLAY.sub("", tvg_name).strip()
                if not titulo:
                    continue
                reg = filmes.get(titulo)
                if reg is None:
                    reg = {"dub": [], "leg": [], "poster": "", "tmdb": 0, "generos": set(), "grupos": set()}
                    filmes[titulo] = reg
                if poster and not reg["poster"]:
                    reg["poster"] = poster
                if tmdb_id and not reg["tmdb"]:
                    reg["tmdb"] = tmdb_id
                gen = extrair_genero(grupo)
                if gen:
                    reg["generos"].add(gen)
                if grupo:
                    reg["grupos"].add(grupo)
                if url not in reg[versao]:
                    reg[versao].append(url)

    print(f"Parse concluído: {len(filmes)} filmes, {len(series)} séries/animes/doramas.")

    # Mede velocidade dos servidores VOD
    latencias = medir_hosts(amostras_host, pular_teste=not testar_velocidade)

    # Salva saúde dos servidores VOD para aviso no painel.html
    try:
        import json
        from datetime import datetime, timezone
        hosts_caidos = sorted([h for h, l in latencias.items() if l >= 90000])
        saude_vod = os.path.join(REPO_DIR, "data", "saude_vod.json")
        os.makedirs(os.path.dirname(saude_vod), exist_ok=True)
        with open(saude_vod, "w", encoding="utf-8") as fp:
            json.dump({
                "data": datetime.now(timezone.utc).isoformat(),
                "servidores_testados": len(latencias),
                "servidores_ativos": len(latencias) - len(hosts_caidos),
                "servidores_caidos": len(hosts_caidos),
                "hosts_caidos": hosts_caidos[:15],
            }, fp, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"Aviso ao salvar data/saude_vod.json: {e}")

    def chave_url(u: str) -> tuple:
        host = urllib.parse.urlsplit(u).netloc.lower()
        # Evita colocar proxy externo lento na frente de links diretos rápidos
        eh_api = 1 if "/api/stream" in u else 0
        return (eh_api, latencias.get(host, 50000.0))

    # Seleciona os 60 prefixos mais frequentes (com >= 10 ocorrências) para compactação `base:`
    bases_lista = [p for p, cnt in contagem_prefixos.most_common(60) if cnt >= 10]
    mapa_bases = {p: i for i, p in enumerate(bases_lista)}

    os.makedirs(out_dir, exist_ok=True)
    # Limpa arquivos antigos da pasta vod/
    for nome_antigo in os.listdir(out_dir):
        if nome_antigo.endswith(".txt"):
            os.remove(os.path.join(out_dir, nome_antigo))

    # Agrupa filmes e séries por letra
    filmes_por_letra = defaultdict(list)
    for titulo, reg in filmes.items():
        filmes_por_letra[gaveta_letra(titulo)].append((titulo, reg))

    series_por_letra = defaultdict(list)
    for (titulo, ano), reg in series.items():
        series_por_letra[gaveta_letra(titulo)].append((titulo, ano, reg))

    letras = sorted(set(filmes_por_letra.keys()) | set(series_por_letra.keys()), key=lambda x: "" if x == "#" else x)

    linhas_indice = [f"base: {i} {b}" for i, b in enumerate(bases_lista)]
    linhas_busca = []
    linhas_fichas = [f"capa: {CAPA_BASE}"]

    for letra in letras:
        f_lista = sorted(filmes_por_letra.get(letra, []), key=lambda x: normalizar_chave(x[0]))
        s_lista = sorted(series_por_letra.get(letra, []), key=lambda x: (normalizar_chave(x[0]), x[1]))
        linhas_indice.append(f"{letra}\t{len(f_lista)}\t{len(s_lista)}\t0")

        # 1. filmes-<LETRA>.txt
        if f_lista:
            out_f = []
            for titulo, reg in f_lista:
                campos = [titulo]
                for v in ("dub", "leg"):
                    urls = sorted(reg[v], key=chave_url)
                    if urls:
                        comp = ",".join(compactar_url(u, mapa_bases) for u in urls)
                        campos.append(f"{v}={comp}")
                if len(campos) > 1:
                    out_f.append("\t".join(campos))
                    m_ano = RE_ANO.search(titulo)
                    ano = m_ano.group(1) if m_ano else ""
                    linhas_busca.append(f"{titulo}\tf\t{letra}\t{ano}")
                    if reg["poster"] or reg["generos"] or reg["tmdb"]:
                        gens = ",".join(sorted(reg["generos"]))
                        linhas_fichas.append(f"f\t{titulo}\t{reg['tmdb']}\t{reg['poster']}\t{gens}")
            with open(os.path.join(out_dir, f"filmes-{letra}.txt"), "w", encoding="utf-8") as fp:
                fp.write("\n".join(out_f) + "\n")

        # 2. series-<LETRA>.txt e series-<LETRA>-<pedaco>.txt
        if s_lista:
            out_s_idx = []
            pedacos = defaultdict(list)
            for idx_s, (titulo, ano, reg) in enumerate(s_lista):
                pedaco = idx_s // SERIES_POR_PEDACO
                eps_itens = sorted(reg["eps"].items(), key=lambda x: (x[0][0], x[0][1], 0 if x[0][2] == "dub" else 1))
                # Conta episódios únicos (temp, ep)
                qtd_eps = len({(t, e) for (t, e, _) in reg["eps"].keys()})
                out_s_idx.append(f"{titulo}\t{ano}\t{pedaco}\t{qtd_eps}")
                linhas_busca.append(f"{titulo}\ts\t{letra}\t{ano}")
                if reg["poster"] or reg["generos"] or reg["tmdb"]:
                    gens = ",".join(sorted(reg["generos"]))
                    linhas_fichas.append(f"s\t{titulo}\t{reg['tmdb']}\t{reg['poster']}\t{gens}")

                bloco = [f"@{titulo}\t{ano}"]
                for (temp, ep, versao), urls in eps_itens:
                    urls_ord = sorted(urls, key=chave_url)
                    comp = ",".join(compactar_url(u, mapa_bases) for u in urls_ord)
                    bloco.append(f"{temp}\t{ep}\t{versao}\t{comp}")
                pedacos[pedaco].append("\n".join(bloco))

            with open(os.path.join(out_dir, f"series-{letra}.txt"), "w", encoding="utf-8") as fp:
                fp.write("\n".join(out_s_idx) + "\n")
            for p_idx, blocos in pedacos.items():
                with open(os.path.join(out_dir, f"series-{letra}-{p_idx}.txt"), "w", encoding="utf-8") as fp:
                    fp.write("\n".join(blocos) + "\n")

    # 3. indice.txt, busca.txt, fichas.txt
    with open(os.path.join(out_dir, "indice.txt"), "w", encoding="utf-8") as fp:
        fp.write("\n".join(linhas_indice) + "\n")
    with open(os.path.join(out_dir, "busca.txt"), "w", encoding="utf-8") as fp:
        fp.write("\n".join(linhas_busca) + "\n")
    with open(os.path.join(out_dir, "fichas.txt"), "w", encoding="utf-8") as fp:
        fp.write("\n".join(linhas_fichas) + "\n")

    # 4. destaques.txt (fileiras da tela inicial)
    linhas_dest = [f"capa: {CAPA_BASE}"]

    def adicionar_fila_filmes(nome_fila: str, filtro, limite: int = 24):
        achados = []
        for titulo, reg in filmes.items():
            if not reg["poster"]:
                continue
            if filtro(titulo, reg):
                m_ano = RE_ANO.search(titulo)
                ano = m_ano.group(1) if m_ano else ""
                achados.append((titulo, gaveta_letra(titulo), ano, reg["poster"], len(reg["dub"])))
        # Prioriza títulos com mais fontes dubladas
        achados.sort(key=lambda x: (-x[4], x[0]))
        if achados:
            linhas_dest.append(f"fila\t{nome_fila}")
            for titulo, let, ano, poster, _ in achados[:limite]:
                linhas_dest.append(f"f\t{titulo}\t{let}\t{ano}\t{poster}")

    def adicionar_fila_series(nome_fila: str, filtro, limite: int = 24):
        achados = []
        for (titulo, ano), reg in series.items():
            if not reg["poster"]:
                continue
            if filtro(titulo, reg):
                achados.append((titulo, gaveta_letra(titulo), ano, reg["poster"], len(reg["eps"])))
        achados.sort(key=lambda x: (-x[4], x[0]))
        if achados:
            linhas_dest.append(f"fila\t{nome_fila}")
            for titulo, let, ano, poster, _ in achados[:limite]:
                linhas_dest.append(f"s\t{titulo}\t{let}\t{ano}\t{poster}")

    adicionar_fila_filmes("Em Alta", lambda t, r: "Filmes - Em Alta" in r["grupos"])
    adicionar_fila_filmes("Lançamentos 2026", lambda t, r: any("Lançamentos" in g for g in r["grupos"]) or "(2026)" in t)
    adicionar_fila_series("Séries em Destaque", lambda t, r: "Séries" in r["generos"])
    adicionar_fila_filmes("Ação", lambda t, r: "Ação" in r["generos"])
    adicionar_fila_filmes("Comédia", lambda t, r: "Comédia" in r["generos"])
    adicionar_fila_filmes("Terror e Suspense", lambda t, r: "Terror" in r["generos"] or "Suspense" in r["generos"])
    adicionar_fila_series("Animes Populares", lambda t, r: "Animes" in r["generos"])

    with open(os.path.join(out_dir, "destaques.txt"), "w", encoding="utf-8") as fp:
        fp.write("\n".join(linhas_dest) + "\n")

    arqs = [a for a in os.listdir(out_dir) if a.endswith(".txt")]
    total_mb = sum(os.path.getsize(os.path.join(out_dir, a)) for a in arqs) / (1024 * 1024)
    print(f"Catálogo VOD fatiado gerado em {out_dir}: {len(arqs)} arquivos ({total_mb:.2f} MB) em {time.monotonic() - t0:.1f}s.")


if __name__ == "__main__":
    import sys
    gerar_vod_fatiado(testar_velocidade="--sem-teste" not in sys.argv)
