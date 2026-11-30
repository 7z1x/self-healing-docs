# CONTEXT — Project 4: Self-Healing Technical Documentation

> File serah-terima. Kalau lanjut pakai AI lain: upload zip project + file ini, lalu bilang
> "Baca CONTEXT.md, lanjutkan dari bagian 'Langkah berikutnya'."

## Spesifikasi (ringkasan dari PDF, Project 4)
GitHub Action yang mendeteksi dokumentasi basi akibat perubahan kode, lalu membuat PR perbaikan
atau menandai untuk direview manusia.
- Fase 1: parse kode jadi chunk (fungsi, class, endpoint, config, CLI; id = path+nama); parse markdown
  per heading (heading path, isi, referensi kode); link graph (heuristik nama + embedding cosine);
  simpan mapping sebagai JSON di repo.
- Fase 2: parse git diff di PR; filter perubahan bermakna (abaikan komentar, whitespace, refactor
  internal, file test); cari section terdampak; verifikasi basi dengan LLM (kode lama, baru, doc).
- Fase 3: perbaikan terarah (hanya bagian basi); validasi LLM kedua; mode auto-fix vs draft+TODO
  berdasarkan confidence.
- Fase 4: Dockerfile + action.yml (input: API key, threshold, auto-merge; output: daftar section basi,
  koreksi); PR perbaikan; komentar ringkasan di PR asal.
- Fase 5: uji di repo open-source nyata; ukur TP, FP, FN, kualitas koreksi; tulis di README.
- Fase 6: siap publish di GitHub Marketplace; skrip demo < 3 menit.

## Keputusan
- Bahasa: Python 3.11+. Kode ada di `src/docheal/`. Penjelasan untuk user dalam Bahasa Indonesia.
- LLM dan embeddings: **Gemini saja** (user hanya punya API key Gemini), SDK `google-genai` 3.6.1.
- Model default: `gemini-3.5-flash` (permintaan user; bisa diganti: `DOCHEAL_MODEL` / input `model`).
  Halaman deprecations Google (dicek 30 Nov 2026): request `gemini-3.5-flash` otomatis diarahkan ke
  `gemini-3.6-flash`. Embeddings: `gemini-embedding-2` (tanpa `task_type`; pakai prefix teks; tiap input
  dibungkus `types.Content` sendiri).
- Gemini 3.x: jangan kirim temperature/top_p/top_k. Pakai `thinking_level`, `response_json_schema`.
- Perubahan dideteksi dengan membandingkan chunk AST (base vs head), bukan baris diff.
- LLM mengembalikan edit search-and-replace (old_text unik), bukan menulis ulang section.
- Auto-fix hanya jika: perubahan simple, validator lolos, guard deterministik lolos (tanpa URL/HTML baru,
  heading & code fence tetap), confidence >= 0.85.
- Isi PR dianggap tidak tepercaya (anti prompt injection). Dockerfile harus set `PYTHONSAFEPATH=1`.
- PR perbaikan menargetkan branch PR asal; PR dari fork hanya diberi komentar.
- Versi action terbaru (dicek 30 Nov 2026): actions/checkout@v7, actions/setup-python@v7.

## Peta file
config.py, models.py, gitutil.py | Fase 1: code_parser.py, doc_parser.py, embeddings.py, graph.py |
Fase 2: changes.py, pipeline.py, prompts.py, llm.py, retry.py | Fase 3: repair.py |
Fase 4: action.py, github_client.py, report.py, cli.py, action.yml, Dockerfile, .dockerignore,
.github/workflows/docheal.yml

## Status
- [x] **Fase 1 selesai & diuji** (`tests/test_phase1.py`, 11 test lulus; ruff bersih).
      Diuji juga pada repo nyata (offline, tanpa embeddings, 30 Nov 2026):
      typer = 1109 chunk, 665 section, 1052 link, ±2,5 dtk; pydantic = 1526 chunk, 691 section,
      2231 link, ±3 dtk. Awalnya typer menghasilkan 41.170 link (nama generik seperti `main`);
      sudah diperbaiki di `graph.name_score`.
      Catatan: angka itu jumlah link, BUKAN ukuran akurasi.
- [x] **Fase 2 selesai & diuji** (`tests/test_phase2.py`; total 27 test lulus). Gemini diuji dengan
      client tiruan, bukan API asli.
- [x] **Fase 3 selesai & diuji** (`tests/test_phase3.py`; total 51 test lulus).
- [x] **Fase 4 selesai & diuji** (`tests/test_phase4.py`; 16 test lulus; ruff bersih).
      File: `action.py` (entry point Action baca event PR, jalan pipeline, post hasil),
      `github_client.py` (bikin branch fix, commit, PR, komentar; deteksi fork),
      `report.py` (format komentar PR + body PR fix; summary line),
      `cli.py` (`docheal check` & `docheal index`; mode `--offline`, `--json`, `--apply`),
      `action.yml` (input: api_key, model, threshold, auto_fix, max_sections, doc_globs, code_globs),
      `Dockerfile` (python:3.11-slim, PYTHONSAFEPATH=1, entrypoint `docheal.action`),
      `.dockerignore`, `.github/workflows/docheal.yml` (trigger PR, checkout v7, concurrency group).
      Catatan: belum pernah dijalankan di GitHub Actions sungguhan (butuh secret GEMINI_API_KEY).
      GitHub client diuji pakai MagicMock; pipeline integritas diuji end-to-end via CLI.

## Repo
Target: `github.com/7z1x/self-healing-docs` (user yang membuat repo kosong; sesi AI ini tidak
diizinkan membuat repo baru). Push ke `main`, satu commit per fase. Tidak perlu zip.

## Batasan yang diketahui
- Hanya Python (+ file config) untuk parsing kode. Prefix router (`APIRouter(prefix=)`) belum digabung.
- Method bernama generik (`run`, `name`) hanya di-link bila kelasnya disebut atau file-nya disebut.

## Langkah berikutnya
Fase 5: uji di repo open-source nyata (fork FastAPI/Pydantic/typer); buat `eval/` dengan kasus uji;
ukur TP, FP, FN, kualitas koreksi; tulis hasilnya di README. Setelah itu Fase 6: polish README,
PANDUAN.md, docs/DEMO_SCRIPT.md, LICENSE, dan skrip demo `scripts/demo.py`.

## Perintah
    python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
    pip install -e ".[dev]"
    pytest && ruff check .

## Catatan serah-terima fase 4
- Semua test fase 1–4 lulus: **67 test, 0 gagal**. Ruff bersih.
- Python 3.13 dipakai untuk uji lokal (3.15 terlalu baru untuk onnxruntime; 3.12 juga OK).
- Commit terakhir: fase 4 (action.yml, Dockerfile, .dockerignore, workflow, 4 modul, test).
- Untuk uji sungguhan: set secret `GEMINI_API_KEY` di repo GitHub, lalu buka PR yang mengubah `.py`.
- `docheal check --offline` bisa dipakai untuk demo tanpa API Gemini (name-matching saja, tanpa
  verifikasi LLM; hasilnya hanya "suspect" tanpa label accurate/fixed/review).
