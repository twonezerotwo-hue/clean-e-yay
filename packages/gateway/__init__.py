"""API ağ geçidi (sv_gateway), kullanım ölçümü (sv_billing) ve B2B uçları (ui_b2b).

Owner onayı 1 Aralık 2026 ("hedef mimarinin geri kalan her işini hallet bitir").
- Kiracı anahtarı: yalnız SHA-256 özeti saklanır; düz anahtar oluşturulurken bir kez döner.
- Kiracı ayrımı: kiracılar yalnız /api/b2b/v1 okuma uçlarını görür (sinyal, kanıt, karne,
  kendi kullanımı); sahibin defteri, pozisyonları, komutları kapalıdır.
- Oran sınırı + günlük kota plan başına (config/plans_v1.0.yaml).
- Lisans kapısı: başkalarına yalnız `third_party_display: yes` verisinden türeyen içerik
  gösterilir (packages/ops/licenses); diğerleri "lisans bekliyor" diye işaretlenir.
"""
