# docheal — Self-Healing Technical Documentation

<p align="center">
  <strong>GitHub Action yang mendeteksi dokumentasi basi akibat perubahan kode, lalu memperbaikinya otomatis dengan Gemini.</strong>
</p>

<p align="center">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-blue">
  <img alt="License MIT" src="https://img.shields.io/badge/License-MIT-green">
  <img alt="Gemini" src="https://img.shields.io/badge/LLM-Gemini-orange">
  <img alt="Tests" src="https://img.shields.io/badge/tests-67%20passed-brightgreen">
</p>

---

## Masalahnya apa?

Setiap tim engineering punya masalah yang sama: **dokumentasi selalu tertinggal dari kode**. Fungsi di-rename, parameter berubah, endpoint dihapus — tapi README tetap menulis versi lama. Tim punya niat baik, tapi review PR tidak cukup, dan tidak ada yang mau habiskan waktu update docs setiap kali kode berubah.

**docheal** menyelesaikan ini dengan cara otomatis: setiap PR yang mengubah kode akan diperiksa, dan kalau ada bagian dokumentasi yang jadi tidak akurat, docheal akan:

- 🔧 **Auto-fix** — buka PR perbaikan untuk perubahan sederhana (rename, default value, signature) dengan confidence tinggi.
- ⚠️ **Flag for review** — tambahkan komentar di PR asal dengan TODO marker untuk perubahan kompleks yang butuh manusia.
- ✅ **Verify accurate** — konfirmasi bahwa section tertentu masih relevan meskipun kode berubah.

---

## Cara kerja

```
PR (kode berubah)
     │
     ▼
┌─────────────────────────────────────────────┐
│  Fase 1: Index                              │
│  Parse kode → chunk (fungsi, class,         │
│  endpoint, config). Parse markdown →        │
│  section. Bangun link graph                 │
│  (heuristik nama + embedding cosine).       │
└─────────────────────────────────────────────┘
     │
     ▼
┌─────────────────────────────────────────────┐
│  Fase 2: Detect                             │
│  Bandingkan chunk AST base vs head          │
│  (bukan baris diff). Filter perubahan       │
│  bermakna (abaikan komentar, whitespace,    │
│  refactor internal, file test). Cari        │
│  section terdampak via link graph.          │
│  Verifikasi basi dengan LLM.                │
└─────────────────────────────────────────────┘
     │
     ▼
┌─────────────────────────────────────────────┐
│  Fase 3: Repair                             │
│  LLM hasilkan edit search-and-replace       │
│  (hanya bagian basi, bukan tulis ulang).    │
│  Validasi independent (pass kedua).         │
│  Guard deterministik (anti prompt           │
│  injection: tanpa URL/HTML baru, heading    │
│  & code fence tetap).                       │
│  Auto-fix jika confidence ≥ 0.85.           │
└─────────────────────────────────────────────┘
     │
     ▼
┌─────────────────────────────────────────────┐
│  Fase 4: GitHub Action                      │
│  Buka PR perbaikan (auto-fix) atau          │
│  komentar ringkasan di PR asal (review).    │
│  PR dari fork hanya dapat komentar.         │
└─────────────────────────────────────────────┘
```

### Tiga pass LLM per section

1. **Verify** — apakah section ini benar-benar basi? (kode lama, kode baru, doc)
2. **Repair** — hasilkan edit minimal untuk bagian yang salah saja
3. **Validate** — reviewer independen cek akurasi, preservation, dan style

LLM hanya boleh mengembalikan **edit search-and-replace** (`old_text` unik), bukan menulis ulang seluruh section. Ini menjaga agar perubahan tetap minimal dan terarah.

---

## Instalasi sebagai GitHub Action

Tambahkan workflow ini di `.github/workflows/docheal.yml` di repo Anda:

```yaml
name: docheal

on:
  pull_request:
    paths:
      - "**/*.py"
      - "**/*.md"
      - "config*.yml"
      - "config*.yaml"
      - "config*.json"
      - "config*.toml"
      - ".env.example"

permissions:
  contents: write
  pull-requests: write

concurrency:
  group: docheal-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0

      - uses: 7z1x/self-healing-docs@main
        with:
          api_key: ${{ secrets.GEMINI_API_KEY }}
          model: gemini-3.5-flash
          threshold: "0.85"
          auto_fix: "true"
          max_sections: "25"
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
```

Set secret `GEMINI_API_KEY` di repo settings (Settings → Secrets and variables → Actions).

### Input

| Input | Wajib | Default | Deskripsi |
|-------|:-----:|---------|-----------|
| `api_key` | ✅ | — | Gemini API key (atau set env `GEMINI_API_KEY`) |
| `model` | ❌ | `gemini-3.5-flash` | Model Gemini |
| `threshold` | ❌ | `0.85` | Confidence minimum untuk auto-fix (0–1) |
| `auto_fix` | ❌ | `true` | Buka PR untuk fix confidence tinggi |
| `max_sections` | ❌ | `25` | Batas section diperiksa per run (cost guard) |
| `doc_globs` | ❌ | `*.md,docs/**/*.md` | Pattern file dokumentasi |
| `code_globs` | ❌ | `**/*.py` | Pattern file kode |

### Output

| Output | Deskripsi |
|--------|-----------|
| `stale_sections` | JSON list ID section yang tidak akurat |
| `summary` | Ringkasan satu baris |

---

## Pakai sebagai CLI

```bash
# Install
python -m venv .venv && source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

# Set API key
export GEMINI_API_KEY="your-key"

# Bangun link graph (simpan ke .docheal/graph.json)
docheal index --ref HEAD --repo .

# Cek dokumentasi basi antara base..head
docheal check main HEAD --repo .

# Mode offline (tanpa embeddings, tanpa API — untuk demo cepat)
docheal check main HEAD --repo . --offline

# Output JSON
docheal check main HEAD --repo . --json

# Terapkan perbaikan ke disk
docheal check main HEAD --repo . --apply
```

---

## Keamanan

Isi PR dianggap **tidak tepercaya** (anti prompt injection):

- Konten repo dibungkus delimiter acak (`<data-{token}>`) dengan instruksi eksplisit untuk tidak mengikuti perintah di dalamnya.
- Guard deterministik menolak koreksi yang menambah URL, link target, atau HTML baru.
- Heading dan code fence tidak boleh berubah (anchor tidak putus).
- Dockerfile set `PYTHONSAFEPATH=1`.
- PR dari fork hanya dapat komentar, tidak bisa di-auto-fix.

---

## Arsitektur

```
src/docheal/
├── config.py          # Settings, glob matching
├── models.py          # CodeChunk, DocSection, Link, Change, Report
├── gitutil.py         # Read-only git (cat-file, diff, merge-base)
├── code_parser.py     # AST parser → chunk (fungsi, class, endpoint, config, CLI)
├── doc_parser.py      # Markdown parser → section (heading, code refs)
├── embeddings.py      # GeminiEmbedder + LocalEmbedder + VectorStore (ChromaDB)
├── graph.py           # Link graph (heuristik nama + embedding cosine)
├── changes.py         # Deteksi perubahan bermakna (AST fingerprint, rename detection)
├── pipeline.py        # Orkestrasi: diff → changes → suspects → verify → repair
├── prompts.py         # Prompt + JSON schema (verify, repair, validate)
├── llm.py             # Gemini client, schema validation
├── retry.py           # Backoff untuk rate limit
├── repair.py          # Apply edits + guard deterministik
├── report.py          # Format komentar PR + body PR fix
├── github_client.py   # GitHub API (branch, commit, PR, comment)
├── action.py          # Entry point GitHub Action
└── cli.py             # CLI (docheal check / docheal index)
```

---

## Teknologi

| Komponen | Pilihan | Alasan |
|----------|---------|--------|
| Bahasa | Python 3.11+ | AST parsing native, ecosystem |
| LLM | Gemini (`gemini-3.5-flash`) | API key user, `thinking_level`, JSON schema |
| Embeddings | `gemini-embedding-2` | Konsisten dengan LLM, ChromaDB cache |
| Vector Store | ChromaDB (file-based) | Tanpa server, persist ke disk |
| Git | `git` CLI + PyGithub | Diff parsing + PR creation |
| CI/CD | GitHub Actions + Docker | Native integration, reproducible |

---

## Testing

```bash
pytest          # 67 test (fase 1–4)
ruff check .    # lint bersih
```

| Fase | Test file | Jumlah |
|------|-----------|--------|
| Fase 1 | `tests/test_phase1.py` | 11 |
| Fase 2 | `tests/test_phase2.py` | 27 |
| Fase 3 | `tests/test_phase3.py` | 51 |
| Fase 4 | `tests/test_phase4.py` | 16 |

Gemini diuji dengan client tiruan (`ScriptedLLM`), bukan API asli — test cepat, deterministik, dan gratis.

---

## Status

- [x] Fase 1 — Code-to-docs mapping (parser, embedding, link graph)
- [x] Fase 2 — Change detection + LLM staleness verification
- [x] Fase 3 — Targeted repair + quality gate
- [x] Fase 4 — GitHub Action (action.yml, Dockerfile, workflow, CLI)
- [ ] Fase 5 — Uji di repo open-source nyata (eval, TP/FP/FN)
- [ ] Fase 6 — Polish untuk Marketplace + demo

---

## License

MIT
