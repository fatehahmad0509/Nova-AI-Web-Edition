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
- Kullanıcı e-posta adresini değiştirebilsin, yeni adresin sahibi olduğunu kanıtlayarak.
- Kullanıcı isterse girişi maile giden bir kodla ikinci bir adıma bağlayabilsin (2FA).
- Hesapta olan biten kritik şeyler kullanıcıya mail olarak bildirilsin: giriş yapıldı,
  şifre değişti, e-posta değişti.

## Hedef olmayanlar

- TOTP (telefondaki kod uygulaması), yedek kodlar, QR. 2FA bu işte yalnızca mail kodudur.
- "Beni hatırla", cihaz listesi, oturum yönetimi ekranı.
- Sosyal giriş (Google vb.).
- Hoş geldin maili, mail şablonu yönetimi, pazarlama maili.
- Giriş bildiriminde konum/şehir bilgisi (geo-IP servisi gerektirir) ve cihaz/tarayıcı
  bilgisi. Bildirimde yalnızca IP ve zaman yazar.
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
değiştirme kod ister. E-posta değiştirmede **yalnızca yeni adrese** kod gider, eski adres
değişiklikten sonra bilgilendirme maili alır. 2FA, `users.is_twofa_active` kolonuyla
kullanıcı başına açılıp kapanır.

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

7. Kod isteme, aşağıdaki 15. maddedeki ortak `POST /users/me/code` uç noktasıyla yapılır
   (`purpose: "password"`).
8. `PUT /users/me/password` `{current_password, code, new_password}` — mevcut şifreyi **ve**
   kodu doğrular, şifreyi değiştirir, diğer oturumları düşürür ve **bu oturum için yeni bir
   token çifti döner** (`TokenResponse`), böylece kullanıcı değişiklikten sonra dışarı
   atılmaz.

### E-posta adresini değiştirme

9. `POST /users/me/email/request-code` `{new_email, current_password}` (kimlik doğrulamalı) —
   mevcut şifreyi doğrular, yeni adres başka bir hesapta kayıtlıysa 409 verir, `email_change`
   amaçlı kodu **yeni adrese** yollar, 204 döner. Bekleyen değişiklik Redis'te kodla aynı
   anahtarda durur (yeni adres + kod birlikte), yani veritabanına "bekleyen e-posta" kolonu
   eklemeye gerek yok. (Benim kararım.)
10. `PUT /users/me/email` `{code}` (kimlik doğrulamalı) — kodu doğrular, adresi değiştirir,
    `is_verified` true kalır (yeni adres kodla kanıtlandı), **eski adrese** "e-postanız
    değiştirildi" bilgilendirme maili gönderir ve güncellenmiş `UserRead` döner.

Mevcut şifrenin de istenmesi benim kararım: e-posta, şifre sıfırlama dahil her şeyin bağlı
olduğu kök: yalnızca açık bir oturumla taşınabilir olmamalı.

Bilinen açık, kullanıcı kararıyla kabul edildi: oturumu ele geçiren biri (açık bırakılmış
bilgisayar, çalınan token) mevcut şifreyi de biliyorsa adresi kendi adresine taşıyabilir;
eski adres bunu ancak olup bittikten sonra öğrenir ve geri alma yolu yoktur, çünkü artık
hesabın adresi saldırganınkidir. Eski adresten de kod istemek (çift onay) bunu kapatırdı;
kullanıcı tek maille yetinmeyi seçti. Yarın fikir değişirse, eklenecek şey eski adrese ikinci
bir `email_change_old` amaçlı kod ve ekranda ikinci bir alandır.

Eşzamanlılık: aynı yeni adresi iki hesap aynı anda onaylarsa, `email` üzerindeki benzersizlik
indeksi kaybedeni reddeder; bu, `UserRepository.create`'teki mevcut desenle aynı şekilde
`IntegrityError` yakalanıp 409'a çevrilir. (Benim kararım.)

### İki faktörlü doğrulama (mail kodu)

`users` tablosuna `is_twofa_active` kolonu eklenir (varsayılan ve `server_default`: false).
Kapalıyken giriş bugünkü gibi çalışır. Açıkken kod **yalnızca iki işlemde** istenir:

- **Giriş.** Asıl kazanç burada; şifre doğru olsa bile token verilmez.
- **Hesap silme.** Geri dönüşü olmayan tek işlem ve bugünkü tek koruması mevcut şifre.
  (Benim kararım — kullanıcı bunu saymamıştı.)

Diğer işlemler zaten kod istiyor: şifre değiştirme, şifre sıfırlama ve e-posta değiştirme
2FA'dan bağımsız olarak kod ister, yani 2FA onlarda hiçbir şeyi değiştirmez.

11. `POST /auth/login` cevabı `LoginResponse`'a döner: `access_token`, `refresh_token`
    (ikisi de opsiyonel) ve `twofa_required: bool = False`. 2FA kapalıysa cevap bugünküyle
    aynı şekli taşır. Açıksa token üretilmez, `login` amaçlı kod maillenir ve
    `{"twofa_required": true}` döner — **200 ile**, çünkü bu bir hata değil, akışın bir
    adımı. (Benim kararım: tek model, frontend tek bayrağa bakar; eski frontend'e yeni
    backend takılmaz çünkü bayrak tanımsız olunca `false` gibi davranır.)
12. `POST /auth/verify-2fa` `{email, code}` — kodu doğrular ve `TokenResponse` döner.
    Şifre burada tekrar istenmez: `login` amaçlı kod **yalnızca şifre doğru girildiyse**
    üretilmiş olabilir, yani kodun varlığı şifrenin bilindiğinin kanıtıdır. Kod tek
    kullanımlık, 10 dakikalık ve 5 denemeliktir.
13. `PUT /users/me/2fa` `{enabled, current_password}` — 2FA'yı açar veya kapatır. Her iki
    yön de mevcut şifreyi ister. (Benim kararım.) Bu yeterli bir engel, çünkü oturumu ele
    geçiren biri mevcut şifreyi bilmiyorsa 2FA'yı kapatamaz; şifreyi değiştirmeyi deneyeceği
    yol da zaten hem mevcut şifreyi hem posta kutusunu istiyor.
14. `DELETE /users/me` bugünkü gibi mevcut şifreyi ister; `is_twofa_active` açıksa gövdeye
    `code` de eklenir ve `delete` amaçlı kod doğrulanır.
15. `POST /users/me/code` `{purpose}` (kimlik doğrulamalı), `purpose` ∈ `password | delete` —
    oturumdaki kullanıcının adresine o amaç için kod yollar, 204. Bu, 7. maddedeki
    `request-code` uç noktasının yerine geçer: iki ayrı uç nokta yerine tek uç nokta, çünkü
    ikisi de aynı işi yapıyor. (Benim kararım.) E-posta değiştirme kendi uç noktasında kalır,
    çünkü gövdesinde yeni adres ve mevcut şifre var.

Şifre sıfırlama 2FA'yı atlatmaz: sıfırlama token döndürmüyor (204), kullanıcı sonrasında
normal girişten geçiyor ve 2FA açıksa orada kod isteniyor.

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
  takılabileceği yeni bir durum eklemiyor. `verify` ve `password` için bu uzunluk gerekli
  değil (ilki yalnızca adresi doğrulanmış yapar, ikincisi mevcut şifreyi de ister), ama
  hepsini aynı uzunlukta tutmak amaca göre farklı uzunluk taşımaktan daha az koda mal oluyor.
- Redis anahtarı amaca göre ayrılır: `auth:code:{purpose}:{user_id}` — `purpose` ∈
  `verify | reset | password | login | email_change | delete`. Bir akışın kodu diğerinde
  kullanılamaz.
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
| Oturum içi değiştirmede/silmede mevcut şifre yanlış | 400 | `INVALID_PASSWORD` |
| Yeni e-posta başka bir hesapta kayıtlı | 409 | `conflict` (mevcut `ConflictError`) |
| Adres başına kod isteme sınırı | 429 | `rate_limited` (mevcut `RateLimitError`) |

2FA gerektiğinde hata dönülmez: `login` 200 + `twofa_required: true` ile cevaplar.

Yeni `AppError` alt sınıfları: `EmailNotVerifiedError` (403), `InvalidCodeError` (400),
`InvalidPasswordError` (400).

### Mevcut kullanıcılar

Migration, var olan tüm satırlar için `is_verified = true` ve `is_twofa_active = false`
yazar. Aksi halde bugünkü her
kullanıcı hesabından kilitlenirdi. (Benim kararım.) `password_changed_at` mevcut satırlarda
`NULL` kalır ve `NULL`, "hiç değiştirilmedi" anlamına gelir — token `iat` kontrolü bu durumda
atlanır. 2FA hiç kimsede açık gelmez: açmak kullanıcının kendi işidir.

### Zaten kayıtlı ve doğrulanmamış bir adresle kayıt

`register` bugünkü davranışını korur: 409 `conflict`. Yeni kod göndermez. Adresin gerçek
sahibi, "şifremi unuttum" akışıyla hesabı devralabilir (madde 6). Not: `register`'ın 409'u
zaten hangi adreslerin kayıtlı olduğunu söylüyor; yeni uç noktaların hep aynı cevabı vermesi
bu sızıntıyı genişletmemek içindir, var olanı kapatmak bu işin kapsamında değil.

### Bildirim mailleri

Kodların yanında üç bilgilendirme maili gider. Hiçbiri kod içermez, hiçbiri cevabı
değiştirmez (hepsi istek akışının dışında, hata yutularak gönderilir):

- **Giriş yapıldı.** Her başarılı girişte, hesabın adresine, "hesabınıza şu IP adresinden
  giriş yapıldı" bilgisiyle. IP, `limiter.py` içindeki mevcut `_client_ip` yardımcısıyla
  okunur — Cloudflare'in `cf-connecting-ip` başlığı, oradaki yorumlara göre bu dağıtımda
  güvenilebilecek tek kaynak; `X-Forwarded-For` bilerek kullanılmıyor. Yardımcı şu an özel
  (`_` önekli), bu akış için dışa açılır. Uç noktanın `Request` nesnesini servise geçirmesi
  gerekir.
  - 2FA açık kullanıcıda bildirim, kod gönderildiğinde değil, giriş **gerçekten
    tamamlandığında** (yani `verify-2fa` token ürettiğinde) gider. (Benim kararım: aksi halde
    mail, girişi tamamlamayan her şifre denemesinde de giderdi.)
  - `POST /auth/refresh` bildirim üretmez: yeni bir giriş değil, var olan oturumun devamı.
    (Benim kararım.)
- **Şifreniz değiştirildi.** Hem oturum içi değiştirmede hem şifre sıfırlamada, hesabın
  adresine.
- **E-postanız değiştirildi.** Yalnızca **eski** adrese, değişiklik tamamlandıktan sonra.

Kullanıcı kararı ve bilinen bedeli: bildirim **her** girişte gider, IP öncekiyle aynı olsa
bile. Brevo ücretsiz planda günde 300 mail sınırı var ve kodlar da aynı kotadan gidiyor; kota
dolarsa duracak şeyler arasında kayıt doğrulama ve şifre sıfırlama da var. Yani bu özellik,
kullanıcı sayısı büyüdükçe önce kotayı, sonra ücretli plana geçişi zorunlu kılar. Sadece IP
değiştiğinde göndermek (bir `last_login_ip` kolonu) bunu büyük ölçüde azaltırdı; kullanıcı her
girişte bildirim almayı tercih etti.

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
- Yeni ekran `/login/2fa`: giriş `twofa_required` dönerse buraya gidilir, e-posta taşınır.
- `SettingsPage`: şifre değiştirme bölümü (kod iste → mevcut şifre + kod + yeni şifre),
  e-posta değiştirme bölümü (yeni adres + mevcut şifre → yeni adrese gelen kod), 2FA
  açma/kapama anahtarı (mevcut şifre ister) ve hesap silme akışına 2FA açıkken kod alanı.
- `store/useAppStore.ts`: her akış için eylemler; şifre değişiminde dönen yeni token çifti
  `tokenStorage.set` ile yazılır.

### Testler

- Mevcut testlerin çoğu kayıt olup hemen giriş yapıyor; hepsi kırılacak. `tests/conftest.py`
  içindeki mevcut `set_user_field` yardımcısı kullanılarak kayıt sonrası kullanıcılar
  doğrulanmış işaretlenir (ya da kayıt yardımcısı bunu kendiliğinden yapar).
- Mail gönderici, FastAPI bağımlılığı olarak enjekte edilir; testler sahte bir göndericiyle
  kodu yakalar. Testler gerçek HTTP isteği atmaz.
- Testlerdeki sahte Redis'in TTL'i desteklemesi gerekiyor (süresi dolmuş kod testi için).
- Bildirim testleri: başarılı girişte bildirim maili gittiği ve içinde test isteğinin IP'si
  geçtiği, `refresh`'te gitmediği, 2FA açıkken yalnızca `verify-2fa` sonrası gittiği,
  şifre değişiminde ve sıfırlamada gittiği — hepsi sahte göndericiden doğrulanır.
- Yeni testler (2FA ve e-posta): 2FA açıkken girişin token vermemesi ve `twofa_required`
  dönmesi, `verify-2fa`'nın token vermesi, 2FA kapalıyken akışın değişmemesi, 2FA açıkken
  kodsuz hesap silme denemesinin reddi, e-posta değiştirmede yanlış şifre, başkasına ait
  adres (409), kod sonrası adresin gerçekten değişmesi ve eski adrese bilgilendirme
  gittiğinin sahte göndericiden doğrulanması.
- Yeni testler: doğrulanmamış giriş reddi, kod doğrulama, süresi dolmuş/yanlış kod, deneme
  limiti, amaçlar arası kod kullanılamaması, şifre sıfırlama sonrası eski token'ın reddi,
  oturum içi değiştirmede yanlış mevcut şifre, var olmayan adrese kod isteme → 204.

### Yayın sırası

Frontend, backend'den **önce** yayınlanır. Tersi sırada, yeni 403 `EMAIL_NOT_VERIFIED`
cevabını henüz tanımayan eski frontend onu "hesabınız askıya alındı" ekranı olarak gösterir
ve yayın penceresi boyunca yeni kayıt olan herkes o ekranı görür. (Benim kararım.)

Migration'daki üç kolon da `server_default` ile gelir (`is_verified` → `true`,
`is_twofa_active` → `false`, `password_changed_at` → yok/`NULL`), böylece eski ve yeni kod
aynı anda ayakta olabilir.

## Oluşturucuya bırakılanlar

- Dosya/modül yerleşimi ve isimleri (mevcut `services/`, `repositories/`, `schemas/`,
  `api/` yapısına uyacak şekilde).
- Mailin metni ve HTML'i.
- Doğrulama/sıfırlama ekranlarının görsel düzeni (mevcut `LoginPage`/`RegisterPage`
  desenlerini izler).
- Tek bir migration mı birkaç mı (`is_verified`, `is_twofa_active` ve `password_changed_at`
  aynı dosyada olabilir).
