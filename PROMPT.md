# Nova AI — E-posta doğrulama, şifre yönetimi, 2FA ve bildirim mailleri

Bu **mevcut ve çalışan** bir uygulamaya eklenen bir özellik setidir. Sıfırdan proje
kurulmayacak; var olan yapı, katmanlar ve desenler korunacak.

## Proje

- Kök: bu depo. Backend: `Nova-AI-Backend/`, frontend: `Nova-AI-Frontend/`.
- Backend: FastAPI + SQLAlchemy (async) + Alembic + PostgreSQL + Redis. Python 3.13.
- Frontend: React + TypeScript + Vite + Tailwind + Zustand + axios.
- Çalışılan dal: `email-verification`.

## Şartname (bağlayıcı)

Ne yapılacağı **tamamen** şurada yazılı:

> `docs/superpowers/specs/2026-12-28-email-verification-design.md`

Bu doküman kullanıcıyla uzun bir tasarım görüşmesinin çıktısıdır. İçindeki kararlar
**yeniden açılmayacak**. Özellikle şu kararlar tartışmaya kapalıdır; "daha iyisi" diye
değiştirme:

- Doğrulanmamış hesap **giriş yapamaz** (403 `EMAIL_NOT_VERIFIED`, token üretilmez).
- Kodlar **8 hane**, Redis'te, `jwt_secret` ile HMAC-SHA256'lanmış, 10 dakika ömürlü,
  kod başına 5 yanlış deneme, tek kullanımlık.
- Mail **Brevo HTTP API** ile gider (`POST https://api.brevo.com/v3/smtp/email`, `httpx`).
  SMTP kullanma: Render ücretsiz planda 25/465/587 portları kapalı.
- E-posta değiştirmede kod **yalnızca yeni adrese** gider; eski adres işlem bitince
  bilgilendirme maili alır. Eski adresten ikinci bir onay **istenmeyecek**.
- 2FA yalnızca mail kodudur (TOTP/QR/yedek kod yok) ve yalnızca **giriş** ile
  **hesap silme** işlemlerinde kod ister.
- Giriş bildirimi **her** başarılı girişte gider, IP aynı olsa bile.
- Migration mevcut satırları `is_verified = true` yapar (yoksa herkes kilitlenir).

Şartnamenin "Oluşturucuya bırakılanlar" bölümündeki şeyler serbesttir (dosya isimleri,
mail metni, ekran düzeni, migration sayısı).

## Yol haritası

`PLAN.md` aşamalara bölünmüş haldedir ve **zaten hazırdır**. Yeniden planlama yapma,
`PLAN.md`'yi baştan yazma; durumu ✅ olmayan ilk aşamadan devam et.

## Komutlar

```bash
# Backend testleri (Nova-AI-Backend/ içinden)
python -m pytest -q
python -m pytest tests/test_auth.py -v

# Frontend derleme (Nova-AI-Frontend/ içinden) — tip kontrolü dahil
npm run build
```

Frontend'de test altyapısı yok; frontend aşamalarının kabul kriteri `npm run build`in
hatasız geçmesi ve değişen ekranların elle gözden geçirilmesidir. Yeni test altyapısı
(vitest vb.) **kurma**, kapsam dışı.

## Ortam değişkenleri

`Nova-AI-Backend/env.example` dosyasına eklenecek yeni anahtarlar:

```
BREVO_API_KEY=
MAIL_FROM_EMAIL=noreply@nova-ai.app
MAIL_FROM_NAME=Nova AI
```

Üçü de `app/config.py` içinde **varsayılanlı** olacak; aksi halde `Settings()` mevcut
ortamlarda ve testlerde patlar.

## Sınırlar

- **Commit/push/deploy yapma.** Değişiklikleri çalışma ağacında bırak.
- Gerçek Brevo'ya istek atma. Testlerde mail göndericisi FastAPI bağımlılığı olarak
  enjekte edilir ve sahte göndericiyle değiştirilir.
- `is_blocked` / hesap askıya alma akışına dokunma (tek istisna: `lib/api.ts` içindeki 403
  kontrolünün durum kodu yerine `error === "ACCOUNT_BLOCKED"` değerine bakacak şekilde
  düzeltilmesi — bu şartnamede var ve zorunludur).
- Veritabanı verisi silme, tablo düşürme yok. Migration yalnızca kolon ekler.

## Bu işin dışındaki iki ön koşul (kodla çözülmez, kullanıcıya bırak)

1. Render'daki `ENVIRONMENT` değeri `development` ise üretimde mailler konsola basılır,
   kimseye gitmez. Final raporda hatırlat.
2. Brevo panelinde `MAIL_FROM_EMAIL` adresinin doğrulanmış gönderen olması gerekir, yoksa
   Brevo gönderimi reddeder. Final raporda hatırlat.

## Yayın sırası (kullanıcıya not)

Frontend backend'den **önce** yayınlanmalı. Tersi sırada, yeni 403 `EMAIL_NOT_VERIFIED`
cevabını tanımayan eski frontend onu "hesabınız askıya alındı" ekranı olarak gösterir.
Final raporda belirt.
