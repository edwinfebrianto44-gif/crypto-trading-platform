# Gemini Flash-Lite: klasifikasi 30 judul berita dalam satu request

Model `gemini-3.5-flash-lite` (modelVersion `gemini-3.5-flash-lite`), 1 request, 2391 ms, token input 644, output 923.
Jawaban diterima untuk 30/30 judul.

- Sentimen sama dengan label referensi: 27/30 (90%)
- Relevansi kripto sama dengan label referensi: 30/30
- Matriks (label -> Gemini): {'neg->neg': 10, 'neg->neu': 1, 'neg->pos': 1, 'neu->neu': 12, 'neu->pos': 1, 'pos->pos': 5}

Label referensi dibuat oleh sub-agent riset (bukan manusia), sampel 30: angka ini indikatif.
Pembanding pada sampel yang sama (runs/news-community/evidence): VADER 40%, FinBERT torch 57%,
FinBERT ONNX int8 40%, CryptoBERT 33%.
