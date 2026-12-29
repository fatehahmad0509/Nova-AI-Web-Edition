# E-posta doğrulama ve şifre yönetimi — tasarım

Tarih: 2026-12-28 · Dal: `email-verification`

## Niyet ve neden

Nova AI bugün kayıt olan herkese anında çalışan bir hesap veriyor: e-postanın gerçek olup
olmadığı, kullanıcıya ait olup olmadığı hiç kontrol edilmiyor. Ayrıca şifre değiştirmenin
hiçbir yolu yok — ne oturum içinden, ne de unutulduğunda. Bu iş, hesabın arkasında gerçek
bir posta kutusu olduğunu garanti etmeyi ve şifreyi güvenli biçimde değiştirilebilir kılmayı
hedefliyor.

## Hedefler

- Kayıttaki e-posta adresinin sahibi olduğu doğrulanmadan hesap kullanılamasın.
- Şifresini unutan kullanıcı, posta kutusu üzerinden hesabını geri alabilsin.
- Oturumu açık kullanıcı şifresini değiştirebilsin.
- Şifre değişince, o anki oturum dışındaki tüm oturumlar düşsün.

## Hedef olmayanlar

- E-posta adresini değiştirme.
- İki faktörlü kimlik doğrulama (2FA/TOTP), "beni hatırla", cihaz listesi.
- Sosyal giriş (Google vb.).
- Hoş geldin maili, bilgilendirme maili, mail şablonu yönetimi.
- Mevcut `is_blocked` / askıya alma akışına dokunmak.

## Başarısızlık sayılacak şeyler (anti-hedefler)

- Mevcut kullanıcıların hesaplarından kilitlenmesi.
- "Bu e-posta kayıtlı mı" bilgisinin yeni uç noktalarla sızdırılması.
- Doğrulanmamış kullanıcının "hesabınız askıya alındı" ekranı görmesi.
- Kullanıcı hatasının (yanlış kod, yanlış şifre) oturum düşmesine yol açması.
- Kodların loglara düşmesi.

## Kısıtlar

- Backend Render'da ücretsiz planda: giden SMTP portları (25/465/587) Eylül 2025'ten beri
  kapalı. Mail yalnızca HTTPS üzerinden gönderilebilir.
- Mevcut `CacheService` Redis hatalarını yutup sessizce geçiyor (`cache_service.py`:
  `set_json`, `get_json`). Kod yazımı bu akışta sessizce başarısız olamaz.
- Tüm hata cevapları `{"success": false, "message": ..., "error": ...}` zarfını kullanıyor;
  yeni hatalar da bu zarfa ve mevcut `AppError` sınıf hiyerarşisine uyacak.
- Frontend bugün **her** 403'ü "hesap askıya alındı" olarak yorumluyor (`lib/api.ts`).

## Yaklaşımlar

İki eksende karar verildi.

**1. Kodlar nerede dursun?**
- *(Seçildi)* **Redis**, mevcut `CacheService` üzerinden. Migration, repository ve temizlik
  işi gerekmiyor; TTL dolunca kod kendiliğinden siliniyor. Bedeli: Redis yeniden başlarsa
  bekleyen kodlar kaybolur (kullanıcı yeniden kod ister).
- Yeni `verification_codes` tablosu. Kalıcı ve denetlenebilir, ama migration + repository +
  süresi geçmişleri silen bir iş gerektiriyor. Tek kullanımlık 10 dakikalık kodlar için fazla.

**2. Brevo'ya nasıl bağlanılsın?**
- *(Seçildi)* **HTTP API** (`POST https://api.brevo.com/v3/smtp/email`), `httpx` ile — zaten
  kurulu. Render ücretsiz planda çalışan tek seçenek bu; Render'ın kendi önerisi de bu.
  Bedeli: kod Brevo'ya özel olur.
- SMTP relay (`aiosmtplib`, o da kurulu). İlk tercih buydu, Render'ın SMTP engeli yüzünden
  elendi. Port 2525 toplulukta çalıştığı bildirilen ama Render'ın belgelemediği bir yol —
  her an kapanabileceği için seçilmedi.

Kullanıcı kararları: doğrulanmamış hesap **giriş yapamaz** (uyarı gösterilip kullandırılmaz);
doğrulama **8 haneli kod** ile; **hem** şifremi unuttum **hem de** oturum içi şifre
değiştirme kod ister.

## Kararlaştırılmış davranış

### Kayıt ve doğrulama

1. `POST /auth/register` hesabı bugünkü gibi açar, ama `is_verified = false` olarak, ve
   "verify" amaçlı 8 haneli bir kod mailler. Cevap bugünkü gibi 201 + `UserRead`.
2. `POST /auth/login` şifre doğruysa bile, hesap doğrulanmamışsa **403 `EMAIL_NOT_VERIFIED`**
   döner ve token üretmez. Bu kontrol, bugünkü `is_blocked` kontrolü gibi **şifre
   doğrulandıktan sonra** yapılır — aksi halde uç nokta, e-posta tahmin eden birine adresin
   kayıtlı olduğunu söyler.
3. `POST /auth/verify-email` `{email, code}` alır, kodu doğrular, `is_verified = true` yapar
   ve **204** döner. Token döndürmez: kullanıcı normal şekilde giriş yapar. (Benim kararım —
   token döndürmek, koda erişen herkese şifresiz oturum vermek demek olurdu.)
4. `POST /auth/resend-verification` `{email}` alır. Hesabın var olup olmadığına, doğrulanmış
   olup olmadığına bakmaksızın **her zaman 204** döner; mail yalnızca gerçekten doğrulanmamış
   bir hesap varsa gider.

### Şifremi unuttum

5. `POST /auth/forgot-password` `{email}` — her zaman 204, mail yalnızca hesap varsa gider.
6. `POST /auth/reset-password` `{email, code, new_password}` — kodu doğrular, şifreyi
   değiştirir, **hesabı doğrulanmış sayar** (posta kutusunun sahibi olduğu kanıtlandı; bu aynı
   zamanda birinin başkasının adresiyle kayıt olup hesabı rehin almasının çıkış kapısıdır),
   diğer tüm oturumları düşürür, 204 döner.

### Oturum içi şifre değiştirme

7. `POST /users/me/password/request-code` (kimlik doğrulamalı, gövdesiz) — oturumdaki
   kullanıcının adresine "change" amaçlı kod yollar, 204.
8. `PUT /users/me/password` `{current_password, code, new_password}` — mevcut şifreyi **ve**
   kodu doğrular, şifreyi değiştirir, diğer oturumları düşürür ve **bu oturum için yeni bir
   token çifti döner** (`TokenResponse`), böylece kullanıcı değişiklikten sonra dışarı
   atılmaz.

### Oturumları düşürme

Bugün iptal mekanizması yalnızca çıkış yapılan refresh token'ın `jti`'sini kara listeye
almak; kullanıcının token'larının bir listesi yok, erişim token'ları da 24 saat yaşıyor.
Bu yüzden `users` tablosuna `password_changed_at` eklenir ve `iat` değeri bundan **eski**
olan token'lar hem `AuthService.refresh` hem `get_current_user` içinde reddedilir
(`UnauthorizedError`). `iat` saniye hassasiyetinde olduğu için karşılaştırma `<` ile yapılır
ve değişiklik sonrası yeni token'lar, `password_changed_at` yazıldıktan **sonra** üretilir.
`password_changed_at`, veritabanı saatinden değil uygulama saatinden ve tam saniyeye
yuvarlanarak yazılır — `iat` de tam saniye olduğu için iki saat kaynağını karıştırmak, aynı
saniyede üretilmiş geçerli bir token'ı reddetmeye ya da tersine kabul etmeye yol açardı.
(Benim kararım.)

### Kod kuralları

- **Her kod 8 hane**, amacı ne olursa olsun. `secrets.randbelow(10**8)` ile üretilir ve başı
  sıfırlı olacak şekilde biçimlendirilir. Tek bir sabit, amaca göre dallanma yok.
  Gerekçe sıfırlama akışından geliyor: sıfırlama kodunu tutturmak doğrudan hesap devri demek
  ve `forgot-password` kimlik doğrulaması istemediği için saldırgan kodları kendi
  tetikleyebiliyor; 6 hanede sınırların çarpımı (kod başına 5 deneme × saatte 5 kod = günde
  ~600 tahmin) bir yıla yayılan ısrarlı saldırıda ~%20'ye çıkıyordu. 8 hane bunu
  istatistiksel olarak anlamsız kılıyor ve yeni bir sayaç, kilit ya da kullanıcının
  takılabileceği yeni bir durum eklemiyor. `verify` ve `change` için bu uzunluk gerekli
  değil (ilki yalnızca adresi doğrulanmış yapar, ikincisi mevcut şifreyi de ister), ama
  hepsini aynı uzunlukta tutmak amaca göre farklı uzunluk taşımaktan daha az koda mal oluyor.
- Redis anahtarı amaca göre ayrılır: `auth:code:{purpose}:{user_id}` — `purpose` ∈
  `verify | reset | change`. Bir akışın kodu diğerinde kullanılamaz.
- Saklanan değer, sunucu sırrıyla (`jwt_secret`) anahtarlanmış bir **HMAC-SHA256**'dır, düz
  sha256 değil: sekiz haneli kodun yalnızca 100.000.000 olasılığı var, düz özet sıradan bir
  makinede saniyeler içinde geri çevrilir. Karşılaştırma `hmac.compare_digest` ile yapılır.
- Ömür: 10 dakika. Yeni kod istemek eskisini geçersiz kılar (aynı anahtara yazılır).
- Yanlış deneme limiti: kod başına 5. Sayaç, mevcut atomik `increment_with_expiry` ile
  tutulur (`auth:code:{purpose}:{user_id}:attempts`). Limit aşılınca kod silinir.
- Başarılı doğrulamada kod silinir (tek kullanımlık).
- Yeni kod verilince yanlış deneme sayacı da sıfırlanır; aksi halde tükenmiş bir sayaç,
  taze kodu daha ilk denemede reddederdi. (Benim kararım.)
- Kod Redis'e **yazılamazsa mail gönderilmez**: `CacheService.set_json` hatayı yuttuğu için
  bu akış, yazdıktan sonra okuyup doğrulayan ya da hatayı yutmayan bir yol kullanır. Aksi
  halde kullanıcı, hiç çalışmayacak bir kod alır.
- Kodlar hiçbir koşulda loglanmaz.
- Adres başına sınır, hesabın var olup olmadığı **kontrol edilmeden önce** sayılır; aksi
  halde 429'un yalnızca kayıtlı adreslerde çıkması, "hep aynı cevap" kuralını delerdi.
  (Benim kararım.)
- Kod isteme uç noktaları (`register`, `resend-verification`, `forgot-password`,
  `request-code`) hem IP hem de hedef adres başına sınırlanır: adres başına 60 saniyede 1,
  saatte 5. IP sınırı mevcut `rate_limit` bağımlılığıyla; adres sınırı, `rate_limit` yalnızca
  `ip` ve `user` desteklediği için servis katmanında `increment_with_expiry` ile.

### Hata kodları

Yeni uç noktalar kullanıcı hatasında **asla 401 dönmez** — 401, frontend'in sessiz token
yenileme ve "oturumunuz doldu" akışını tetikler. Hepsi 400 döner:

| Durum | HTTP | `error` |
|---|---|---|
| Doğrulanmamış hesap giriş denemesi | 403 | `EMAIL_NOT_VERIFIED` |
| Kod yanlış / süresi dolmuş / yok | 400 | `INVALID_CODE` |
| Çok fazla yanlış deneme | 400 | `INVALID_CODE` (kod silinir, ayrı kod verilmez) |
| Oturum içi değiştirmede mevcut şifre yanlış | 400 | `INVALID_PASSWORD` |
| Adres başına kod isteme sınırı | 429 | `rate_limited` (mevcut `RateLimitError`) |

Yeni `AppError` alt sınıfları: `EmailNotVerifiedError` (403), `InvalidCodeError` (400),
`InvalidPasswordError` (400).

### Mevcut kullanıcılar

Migration, var olan tüm satırlar için `is_verified = true` yazar. Aksi halde bugünkü her
kullanıcı hesabından kilitlenirdi. (Benim kararım.) `password_changed_at` mevcut satırlarda
`NULL` kalır ve `NULL`, "hiç değiştirilmedi" anlamına gelir — token `iat` kontrolü bu durumda
atlanır.

### Zaten kayıtlı ve doğrulanmamış bir adresle kayıt

`register` bugünkü davranışını korur: 409 `conflict`. Yeni kod göndermez. Adresin gerçek
sahibi, "şifremi unuttum" akışıyla hesabı devralabilir (madde 6). Not: `register`'ın 409'u
zaten hangi adreslerin kayıtlı olduğunu söylüyor; yeni uç noktaların hep aynı cevabı vermesi
bu sızıntıyı genişletmemek içindir, var olanı kapatmak bu işin kapsamında değil.

### Mail gönderimi

Mail, isteğin akışı **dışında** gönderilir (FastAPI `BackgroundTasks`) ve Brevo'dan dönen
hata yutulur, yalnızca loglanır. Bunun sebebi "hep aynı cevabı dön" anti-hedefi: gönderim
hatasını cevaba yansıtmak, hangi adreslerin kayıtlı olduğunu ve Brevo'nun o adrese ne
dediğini sızdırır. `register` de gönderim başarısız olsa bile 201 döner — hesap açılmıştır,
tekrar denemek 409 verirdi; kullanıcının yolu "tekrar kod gönder"dir. (Benim kararım.)

Ön koşul (kodla ilgisi yok, ama bu iş onsuz çalışmaz): gönderen adresin Brevo'da doğrulanmış
olması gerekiyor. Doğrulanmamış bir adresten gönderim Brevo tarafından reddedilir.

### Yapılandırma

Yeni ayarlar (`app/config.py`), hepsi varsayılanlı — aksi halde `Settings()` mevcut
ortamlarda ve testlerde patlar:

- `brevo_api_key: str = ""`
- `mail_from_email: str = "noreply@nova-ai.app"`
- `mail_from_name: str = "Nova AI"`

`environment == "development"` iken, anahtar boşsa kod konsola basılır ve mail gönderilmez.
Üretimde anahtar boşsa uygulama **açılışta yüksek sesle** başarısız olur (`main.py`
`lifespan`) — sessizce mail göndermeyen bir üretim ortamı, bu işin tamamını işlevsiz kılar.
Bu kontrol kapalı tarafa düşer: `environment` değeri tam olarak `development` değilse
(yazım hatası, boş değer, `prod`, `staging` — hepsi) anahtar zorunludur. (Benim kararım.)
Geliştirmede kodun konsola basılması, "kodlar loglanmaz" kuralının bilinçli istisnasıdır.

### Frontend

- `lib/api.ts`: 403 dalı artık **durum koduna değil** `response.data.error === "ACCOUNT_BLOCKED"`
  değerine bakar; `normalizeError` için de aynısı. (Yan fayda: `chat_service.py`'deki iki
  `ForbiddenError` — başkasının sohbetine erişim — bugün yanlışlıkla askıya alma ekranını
  açıyor, bu düzeltme onu da kapatır.)
- `types/api.ts`: `ApiErrorShape`'e `error` alanı eklenir — ekranlar `EMAIL_NOT_VERIFIED` ile
  `INVALID_CODE`'u ayırt edebilsin diye. (Benim kararım.)
- 403 kontrolü yalnızca interceptor'da değil, `refreshAccessToken` içinde ve `init()`
  içindeki açılış kontrolünde de aynı şekilde `error` değerine bakacak şekilde düzeltilir —
  üçü de bugün durum koduna bakıyor. (Benim kararım.)
- `AUTH_ENDPOINTS` listesine yeni kimlik doğrulamasız uç noktalar eklenir.
- `RegisterPage`: başarıda `/login` yerine doğrulama ekranına gider, e-postayı taşıyarak.
- `LoginPage`: `EMAIL_NOT_VERIFIED` hatasında doğrulama ekranına yönlendirir.
- Yeni ekran `/verify`: 8 hane girişi, "tekrar gönder" (60 sn geri sayımlı).
- Yeni ekran `/forgot-password`: adres → kod + yeni şifre, iki adım tek sayfada.
- `SettingsPage`: şifre değiştirme bölümü (kod iste → mevcut şifre + kod + yeni şifre).
- `store/useAppStore.ts`: her akış için eylemler; şifre değişiminde dönen yeni token çifti
  `tokenStorage.set` ile yazılır.

### Testler

- Mevcut testlerin çoğu kayıt olup hemen giriş yapıyor; hepsi kırılacak. `tests/conftest.py`
  içindeki mevcut `set_user_field` yardımcısı kullanılarak kayıt sonrası kullanıcılar
  doğrulanmış işaretlenir (ya da kayıt yardımcısı bunu kendiliğinden yapar).
- Mail gönderici, FastAPI bağımlılığı olarak enjekte edilir; testler sahte bir göndericiyle
  kodu yakalar. Testler gerçek HTTP isteği atmaz.
- Testlerdeki sahte Redis'in TTL'i desteklemesi gerekiyor (süresi dolmuş kod testi için).
- Yeni testler: doğrulanmamış giriş reddi, kod doğrulama, süresi dolmuş/yanlış kod, deneme
  limiti, amaçlar arası kod kullanılamaması, şifre sıfırlama sonrası eski token'ın reddi,
  oturum içi değiştirmede yanlış mevcut şifre, var olmayan adrese kod isteme → 204.

### Yayın sırası

Frontend, backend'den **önce** yayınlanır. Tersi sırada, yeni 403 `EMAIL_NOT_VERIFIED`
cevabını henüz tanımayan eski frontend onu "hesabınız askıya alındı" ekranı olarak gösterir
ve yayın penceresi boyunca yeni kayıt olan herkes o ekranı görür. (Benim kararım.)

Migration'daki iki kolon da `server_default` ile gelir (`is_verified` → `true`,
`password_changed_at` → yok/`NULL`), böylece eski ve yeni kod aynı anda ayakta olabilir.

## Oluşturucuya bırakılanlar

- Dosya/modül yerleşimi ve isimleri (mevcut `services/`, `repositories/`, `schemas/`,
  `api/` yapısına uyacak şekilde).
- Mailin metni ve HTML'i.
- Doğrulama/sıfırlama ekranlarının görsel düzeni (mevcut `LoginPage`/`RegisterPage`
  desenlerini izler).
- Tek bir migration mı iki mi (`is_verified` + `password_changed_at` aynı dosyada
  olabilir).
