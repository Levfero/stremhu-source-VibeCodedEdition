---
doc_id: "feature-pa09-lazy-token-is-video"
title: "PA09 — lusta tokenaláírás és O(1) videó-ellenőrzés"
kind: "feature-overview"
status: "implemented-branch"
audience: ["developer", "ai-agent"]
tags: ["PA09", "performance", "token", "is_video", "content_types", "stream-list"]
source_commit: null
baseline: "origin/main@8ebef10a (PR #37); A/B Docker: stremhu-source:pa-a vs stremhu-source:pa-b"
verification: "Docker Desktop A/B, rotált A,B,B,A, 5 ismétlés, cold/next_episode; ujjlenyomat azonos minden futásban; Ruff, basedpyright, pytest"
structure_reviewed: "2026-12-15"
related_docs: ["docs/feature/main-audit.md", "docs/AI-INDEX.md"]
source_paths: ["server/app/modules/torrent_streams/schemas.py", "server/app/modules/torrent_streams/utils/resolver_helpers.py", "server/app/common/torrent_info.py", "server/app/modules/relay/entities.py", "scripts/benchmark_pa_stream_list.py"]
---

# PA09 — lusta tokenaláírás és O(1) videó-ellenőrzés

<!-- doc-nav:start -->
**Navigáció:** [Dokumentáció](../README.md) · [AI-index](../AI-INDEX.md)

> **Státusz:** A branchen implementálva és mérve; a `main`-be még nincs beolvasztva.

**Kapcsolódó:** [Main teljesítményaudit (PA09)](main-audit.md#pa09)

<details>
<summary>Fejezetek / közvetlen ugrás</summary>

- [Cél](#doc-cel)
- [Változtatások](#doc-valtozasok)
- [Mérés (Docker A/B)](#doc-meres)
- [Diffmátrix és invariánsok](#doc-diffmatrix)
- [Kapuk és korlátok](#doc-kapuk)

</details>
<!-- doc-nav:end -->

<!-- doc-anchor:doc-cel -->
<a id="doc-cel"></a>
## Cél

A PA09 két mérve azonosított, de addig nem módosított tétele: a streamlista-feloldás
tokenaláírása (5–8%) és a fájlonkénti `is_video` ellenőrzés (~4%), illetve a levágott
streamekre is elkészült token.

<!-- doc-anchor:doc-valtozasok -->
<a id="doc-valtozasok"></a>
## Változtatások

- **Lusta tokenaláírás** (`torrent_streams/schemas.py`): a `play_url` és a felirat-URL
  (`sub_stream_token`, ugyanaz a `playback_id`) lusta; a aláírás az `ensure_play_url` /
  `ensure_urls` metódusokban fut (a szűrés után), a bemenet slots `StreamSignSpec` /
  `SubSignSpec` dataclassban. A közvetlen `TorrentStream(play_url=...)` /
  `TorrentStreamSubtitle(url=...)` konstrukció, a `playUrl` alias és a `model_dump` megmarad;
  nincs `__init__`-csomagolás. A dedup `primary.copy_play_url_from(stream)`-tel másol, korai
  aláírás nélkül.
- **O(1) videó-ellenőrzés** (`common/torrent_info.py`): `VIDEO_EXTENSIONS` frozenset a
  `content_types.EXTENSION_TO_CONTENT_TYPE`-ból + `has_video_extension` (a `#`/`?`/space
  sanitizációval); ezt használja `resolver_helpers.is_video`, `common/torrent_info.py` és
  `relay/entities.py` (ne fordított réteg-függőség). Nincs név-LRU (hideg egyedi nevekkel
  0% találati arány).
- **Benchmark-bővítés** (`scripts/benchmark_pa_stream_list.py`): `--cut` mód (smart filter be +
  720p kizárás), hogy streamek tényleg vagjanak; a meglévő esetek no-regresszió-kontrollok.

<!-- doc-anchor:doc-meres -->
<a id="doc-meres"></a>
## Mérés (Docker A/B)

Docker Desktop, `--network none --cpus 2 --memory 2g`, rotált A,B,B,A, 5 ismétlés, mindhárom
eset (movie, series, anime), cold és next_episode, normál és `--cut` mód.

Pinolt image-ek (SHA256):
- **A** = `origin/main@8ebef10a` → `stremhu-source:pa-a` `sha256:1365967e77c29122e01799e8811b0123bce43316650a786f20029744fc792ae0`
- **B** = branch → `stremhu-source:pa-b` `sha256:324502f588c07ab7ba0ea4a9028d50b50dd868f96047bddd949c4804da333d8c`

Eredményfájlok: [`main-audit/results/`](main-audit/results/) (`n4-*.json`, `c4-*.json`).

Falióra-median és loop-kimaradás-median (ms), A → B:

| eset / mód | A wall | B wall | A stall | B stall |
|---|---|---|---|---|
| movie/cold, `--cut` | 49,1 | **42,4** | 6,4 | 7,8 |
| movie/next, `--cut` | 49,0 | **35,8** | 6,2 | 6,6 |
| series/cold, `--cut` | 246,8 | **226,9** | 6,7 | 8,1 |
| series/next, `--cut` | 106,3 | **86,1** | 6,3 | 6,5 |
| anime/cold, `--cut` | 388,8 | **349,6** | 9,4 | 8,1 |
| anime/next, `--cut` | 63,5 | **59,6** | 6,2 | 6,2 |
| movie/cold, normál | 71,8 | 76,9 | 8,6 | 8,2 |
| movie/next, normál | 60,0 | 64,4 | 8,2 | 8,1 |
| series/cold, normál | 313,1 | 315,9 | 10,2 | 8,2 |
| series/next, normál | 118,2 | 118,7 | 8,8 | 8,2 |
| anime/cold, normál | 365,4 | **362,3** | 8,6 | 8,4 |
| anime/next, normál | 74,6 | **67,2** | 6,7 | 7,1 |

A loop-kimaradás minden futásban ~6–10 ms (a PA01 5 ms-os kooperatív szelet invariánsa
megőrződik; a korábbi 20–27 ms-es regresszió a `ensure_urls` ciklus `cooperative.checkpoint()`
hiányából származott, és eltűnt).

GC-max: normál A `[12,10,34,11,43,4]` vs B `[14,11,36,12,42,4]`; `--cut` A `[8,7,30,6,42,3]`
vs B `[9,7,32,8,42,3]`. A kimeneti ujjlenyomat minden futásban azonos.

**Docker smoke (B, `--network none`):** health 200; register 201; manifest rossz kulccsal 401;
`docker stop` exit 0. A movie/series stream 200 egyszeri futásban nem capturálható (friss DB
bootstrap-korlát), lemaradásként jelölve.

<!-- doc-anchor:doc-kapuk -->
<a id="doc-kapuk"></a>
## Kapuk és korlátok

- **PA09/a gate (csomagonként):** a `--cut` eseteken zajon túli csökkenés (movie/cold 49,1 →
  42,4; series/next 106,3 → 86,1), azonos ujjlenyomat; a normál movie/cold nem regresszál
  tartósan (71,8 → 76,9, zajon belül), a korábbi duplikált `humanize.naturalsize`-hibától
  függetlenül.
- **PA09/b gate:** anime/cold normál 365,4 → 362,3 és a `--cut` anime/cold 388,8 → 349,6;
  azonos kimenet.
- **Korlát:** a normál movie/cold és movie/next B ~7%-kal lassabb (zajon belül); a series/cold
  azonos; a GC normálban +2 a streamenkénti sign-spec allocból; a movie/series stream 200 a
  smoke-ban nincs capturálva.

<!-- doc-anchor:doc-diffmatrix -->
<a id="doc-diffmatrix"></a>
## Diffmátrix és invariánsok

| Terület | `origin/main` | ez a branch |
|---|---|---|
| Tokenaláírás | mohó, from_imdb_id/from_torrent_id-ban | csak `from_imdb_id` lusta (`ensure_play_url`/`ensure_urls`, slots spec); `from_torrent_id` mohó marad |
| Dedup play_url | `primary.play_url = stream.play_url` | `primary.copy_play_url_from(stream)` |
| Videó-ellenőrzés | `content_types.get_content_type` fájlonként | `has_video_extension` O(1), `common/`-ben |
| Pydantic szerződés | play_url/url mező | mező megmarad (alias, model_dump), nincs `__init__` |

Invariánsok: kimenet/sorrend bájtra azonos (ujjlenyomat); a `playback_id` a stream és a felirat
URL-je között azonos; közvetlen konstrukció + `model_dump`/`playUrl` alias megmarad.