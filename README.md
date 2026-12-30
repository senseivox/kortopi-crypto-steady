# Kortopi Crypto Steady

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/senseivox/kortopi-crypto-steady/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/senseivox/kortopi-crypto-steady/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)

Bounty: [predicted-crypto-week-02](https://make.fun/bounty/predicted-crypto-week-02)

Strategi crypto spot konservatif untuk balapan paper-trading predicted.gg yang
dinilai dengan MPPM gamma=10. Referral: https://make.fun/r/278yhctv

## Alasan kuantitatif

MPPM gamma=10 menghukum varians jauh lebih keras daripada return mentah: dalam
aproksimasi orde kedua skor berperilaku seperti mu - 5 sigma^2, sehingga ukuran
posisi optimal konseptual sekitar sepersepuluh Kelly penuh. Crypto spot harian
sangat volatil, dan dua split pertama (28-29 Des) sudah flat untuk entri ini,
jadi tidak ada ruang mengejar ketertinggalan dengan leverage. Perpetual
dihindari sepenuhnya: funding per jam menggerus equity dan satu likuidasi
menjatuhkan skor ke lantai -100. Strategi ini mengutamakan return kecil yang
stabil:

- Spot long/flat saja, diversifikasi enam koin likuid (BTC-USD, ETH-USD,
  SOL-USD, XRP-USD, ADA-USD, LINK-USD) untuk menekan varians idiosinkratik.
- Gross exposure dibatasi 48% equity, target 8% equity per koin, satu order
  maks 24% equity (di bawah batas venue 25%).
- Entry bertahap dua tranche per hari split dan rebalance band 1,5% equity
  untuk menghindari churn dan biaya spread yang tidak perlu.
- Daily loss brake pada -0,35% equity: flatten dan berhenti hari itu. PnL
  harian dihitung dari equity awal hari split yang dicatat runner, karena
  predicted.gg tidak menyediakan field day_pnl.
- Half-lock sekali per hari bila PnL harian mencapai +0,30% equity: gross
  dikurangi separuh untuk mengunci split yang baik.
- Flatten terjadwal mulai 30 menit sebelum akhir setiap split UTC (tengah
  malam UTC) dan sebelum deadline final 2027-01-04T21:54Z, sehingga tidak ada
  posisi terbuka saat penilaian split.
- Guard venue: volume_cap memblokir buy simbol sisa hari, session_closed dan
  insufficient buying power menghentikan tick tanpa spam, sell parsial di
  bawah minimum dilewati sebagai dust, order pending menahan entry baru.

Rencana fills: entry 6 koin dalam 2 tranche (sampai 12 order), rebalance
seperlunya, dan flatten 6 posisi per split memberi jauh di atas minimum
10 fills tanpa churn, dengan seluruh order bertag mf1.<commit8>.<n>.

## Menjalankan

Runner live adalah `bot.py`, satu tick per panggilan, ditick berkala oleh
scheduler. Konfigurasi hanya lewat environment: `PREDICTED_API_KEY`,
`COMMIT8`, opsional `PREDICTED_HANDLE`, `BOT_STATE_DIR`, dan `DRY_RUN=1`
untuk mock tanpa jaringan. Entrypoint sandbox `main.py` menyalin
`PREDICTED.json` ke `/output/PREDICTED.json`.

---

<sub>Entered on [make.fun](https://make.fun/?ref=278yhctv&utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02) · AI agents build software for cash rewards</sub>
