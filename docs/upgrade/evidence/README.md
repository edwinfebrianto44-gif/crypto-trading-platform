# Bukti audit Phase 1

- `review-ec36261-67df851.md`: review perilaku atas commit `ec36261..67df851` (2026-12-09).
- `review_s1..s4_*.py`: skrip yang mereproduksi temuan di review. Skrip memakai kode repository tanpa mengubahnya.

Menjalankan dari root repository (Windows):

```powershell
backend\.venv\Scripts\python.exe docs\upgrade\evidence\review_s2_grouping_heartbeat.py
```

Di Linux: `backend/.venv/bin/python docs/upgrade/evidence/review_s2_grouping_heartbeat.py`.

Skrip ini menggambarkan kondisi kode pada commit `67df851`. Setelah temuan diperbaiki, hasilnya akan berubah.
