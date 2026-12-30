# PLAN.md — E-posta doğrulama, şifre yönetimi, 2FA ve bildirim mailleri

**Şartname:** `docs/superpowers/specs/2026-12-28-email-verification-design.md` (bağlayıcı)
**Gereksinimler:** `PROMPT.md`
**Dal:** `email-verification`

Durum anahtarı: `⬜ yapılmadı` · `🔄 devam ediyor` · `✅ bitti` · `⛔ BLOCKED`

Aşamalar bağımlılık sırasındadır. Bir aşama bitmeden ona bağımlı aşamaya geçme.
`[backend]` aşamaları bitmeden `[frontend]` aşamalarına başlama.

**Riskli aşamalar** (orkestratör: bu aşamalardan hemen sonra kısa review döngüsü):
Aşama 3, Aşama 4, Aşama 7.

---

## Ortak kurallar (her aşama için geçerli)

- Yeni mantık test edilir. Backend testleri `Nova-AI-Backend/` içinden
  `python -m pytest -q` ile çalışır ve **tamamı** yeşil olmadan aşama ✅ olmaz.
- Kodlar (8 haneli doğrulama kodları) hiçbir log satırına, hiçbir hata mesajına,
  hiçbir test çıktısına yazılmaz. Tek istisna: `environment == "development"` ve
  `BREVO_API_KEY` boşken konsola basılması.
- Yeni uç noktalar kullanıcı hatasında **asla 401 dönmez** (401 frontend'de sessiz token
  yenileme + "oturum doldu" akışını tetikler). Yanlış kod ve yanlış şifre → **400**.
- Mail gönderimi isteğin akışı dışındadır (`BackgroundTasks`) ve hatası yutulur; cevabı
  hiçbir koşulda değiştirmez.
- Mevcut katman yapısı korunur: uç nokta → servis → repository. Uç noktada iş mantığı yok.

## Gözden kaçması muhtemel girdiler

Şartnamenin açıkça söylemediği ama gerçek kullanımda karşılaşılacak durumlar. Her biri,
sahibi olan aşamanın kabul kriterine testiyle birlikte eklendi:

1. **Var olmayan adrese `verify-email` / `reset-password` çağrısı.** 404 dönmek hangi
   adreslerin kayıtlı olduğunu sızdırır; cevap 400 `INVALID_CODE` olmalı. (Aşama 3, Aşama 4)
2. **E-posta adresinde büyük/küçük harf farkı.** Adres başına kota adresle anahtarlanıyor;
   küçük harfe çevrilmezse `Ali@x.com` ve `ali@x.com` ayrı kova olur ve sınır delinir.
   (Aşama 2)
3. **Kullanıcının kendi mevcut adresine geçmeyi denemesi.** Benzersizlik kontrolü kendi
   hesabını bulur; cevap 409 olmalı, 500 değil. (Aşama 6)
4. **Redis okunamıyorken kod doğrulama.** `CacheService.get_json` hatayı yutup `None`
   döndürüyor, yani kod reddedilir — doğru taraf bu, ama test bunu pinlemeli; açılmamalı.
   (Aşama 2)
5. **Askıya alınmış (`is_blocked`) hesabın `verify-2fa` çağırması.** Giriş adımını geçmiş
   olabilir; bu uç nokta da `is_blocked` ve `is_verified` kontrollerinden geçmeli. (Aşama 7)

---

## Aşama 1 — Veritabanı kolonları ve migration ✅ `[backend]`

**Dosyalar**
- Değiştir: `Nova-AI-Backend/app/models/user.py`
- Oluştur: `Nova-AI-Backend/alembic/versions/0006_add_email_verification_and_twofa.py`
- Değiştir: `Nova-AI-Backend/app/schemas/user.py` (`UserRead`)

**Yapılacak**
- `User` modeline üç kolon: `is_verified: bool` (`default=False`,
  `server_default=text("true")`), `is_twofa_active: bool` (`default=False`,
  `server_default=text("false")`), `password_changed_at: datetime | None`
  (`DateTime(timezone=True)`, nullable).
- `server_default` değerlerine dikkat: `is_verified` sunucu varsayılanı **true**'dur
  (mevcut satırlar kilitlenmesin diye), ama Python tarafı varsayılanı **False**'tur (yeni
  kayıtlar doğrulanmamış başlasın diye). İkisi bilerek farklıdır, eşitleme.
- Migration üç kolonu ekler. `password_changed_at` mevcut satırlarda `NULL` kalır ve
  `NULL` "hiç değiştirilmedi" demektir.
- `UserRead`'e `is_verified` ve `is_twofa_active` alanları eklenir (frontend bunlara bakacak).

**Kabul kriteri**
- `python -m pytest -q` yeşil (bu aşamada davranış değişmediği için mevcut testler geçmeli).
- Migration ileri ve geri çalışır: `alembic upgrade head` ve `alembic downgrade -1`.

---

## Aşama 2 — Kod altyapısı, mail göndericisi ve yapılandırma ✅ `[backend]`

**Dosyalar**
- Oluştur: `Nova-AI-Backend/app/services/verification_code_service.py`
- Oluştur: `Nova-AI-Backend/app/services/mail_service.py`
- Değiştir: `Nova-AI-Backend/app/config.py`, `Nova-AI-Backend/env.example`
- Değiştir: `Nova-AI-Backend/app/core/exceptions.py`
- Değiştir: `Nova-AI-Backend/app/core/limiter.py`
- Değiştir: `Nova-AI-Backend/app/main.py` (`lifespan`)
- Değiştir: `Nova-AI-Backend/tests/conftest.py`
- Test: `Nova-AI-Backend/tests/test_verification_codes.py`

**Yapılacak**
- `CodePurpose(StrEnum)`: `VERIFY = "verify"`, `RESET = "reset"`, `PASSWORD = "password"`,
  `LOGIN = "login"`, `EMAIL_CHANGE = "email_change"`, `DELETE = "delete"`.
- `VerificationCodeService(cache: CacheService)`:
  - `async def issue(user_id: str, purpose: CodePurpose, payload: dict | None = None) -> str`
    — 8 haneli kodu `secrets.randbelow(10**8)` ile üretir, başı sıfırlı biçimlendirir,
    `auth:code:{purpose}:{user_id}` anahtarına `jwt_secret` ile HMAC-SHA256'lanmış halini
    (+ varsa `payload`) 600 saniye TTL ile yazar, yanlış deneme sayacını siler ve **düz
    kodu döndürür**. `CacheService.set_json` hatayı yuttuğu için yazdıktan sonra geri okuyup
    doğrular; doğrulayamazsa istisna fırlatır (çağıran mail göndermez).
  - `async def verify(user_id: str, purpose: CodePurpose, code: str) -> dict`
    — `hmac.compare_digest` ile karşılaştırır. Başarılıysa anahtarı ve sayacı siler, saklanan
    `payload`ı (yoksa `{}`) döndürür. Başarısızsa `increment_with_expiry` ile
    `auth:code:{purpose}:{user_id}:attempts` sayacını artırır, 5'i aşınca kodu siler ve her
    durumda `InvalidCodeError` fırlatır.
  - `async def enforce_email_quota(email: str) -> None` — adres başına 60 saniyede 1, saatte
    5. `increment_with_expiry` ile, aşılırsa `RateLimitError`. Anahtar, adres **küçük harfe
    çevrilerek** kurulur; aksi halde `Ali@x.com` ile `ali@x.com` ayrı kova olur ve sınır
    delinir.
- `MailService` ve `get_mail_service()` FastAPI bağımlılığı. Tek giriş noktası:
  `async def send(to_email: str, subject: str, html: str) -> None`. Üstüne ince sarmalayıcılar:
  `send_code(to_email, purpose, code)`, `send_login_notice(to_email, ip, when)`,
  `send_password_changed(to_email)`, `send_email_changed(to_old_email, new_email)`.
  Gönderim `httpx` ile `POST https://api.brevo.com/v3/smtp/email`, `api-key` başlığıyla.
  Hata yutulur ve loglanır (kod loglanmaz). `environment == "development"` ve anahtar boşsa
  gönderim yerine konsola basılır.
- `app/core/exceptions.py`: `EmailNotVerifiedError` (403, `EMAIL_NOT_VERIFIED`),
  `InvalidCodeError` (400, `INVALID_CODE`), `InvalidPasswordError` (400, `INVALID_PASSWORD`).
- `app/core/limiter.py`: `_client_ip` → `client_ip` (dışa açılır). Modül içindeki kullanımı
  da güncellenir.
- `app/config.py`: `brevo_api_key: str = ""`, `mail_from_email: str = "noreply@nova-ai.app"`,
  `mail_from_name: str = "Nova AI"`. `env.example`'a üçü de eklenir.
- `app/main.py` `lifespan`: `environment` tam olarak `development` **değilse** ve
  `brevo_api_key` boşsa açılışta istisna fırlatır (kapalı tarafa düşer: `prod`, `staging`,
  boş değer, yazım hatası — hepsinde anahtar zorunlu).
- `tests/conftest.py`: sahte Redis'e TTL desteği (süresi dolmuş kod testi için) ve sahte mail
  göndericisi. Sahte gönderici gönderilen maillerin listesini tutar; testler kodu oradan
  okur. `app.dependency_overrides[get_mail_service]` ile bağlanır. Testler gerçek HTTP isteği
  atmaz.

**Kabul kriteri**
- `python -m pytest tests/test_verification_codes.py -v` yeşil ve şunları kapsar: üretilen
  kodun 8 hane olması, doğru kodun geçmesi, yanlış kodun `InvalidCodeError` vermesi, 5
  yanlış denemeden sonra doğru kodun bile reddedilmesi, bir amacın kodunun başka amaçta
  çalışmaması, süresi dolmuş kodun reddedilmesi, yeni kod verilince sayacın sıfırlanması,
  Redis yazımı doğrulanamadığında istisna fırlatılması; Redis okunamıyorken (sahte Redis
  `None` döndürürken) doğrulamanın **reddetmesi** (açılmaması); kotanın büyük/küçük harf
  farkıyla delinememesi.
- `python -m pytest -q` tamamı yeşil.

---

## Aşama 3 — Kayıt doğrulaması ve giriş kapısı ✅ `[backend]` **(riskli)**

**Dosyalar**
- Değiştir: `Nova-AI-Backend/app/api/auth.py`, `app/services/auth_service.py`,
  `app/schemas/auth.py`, `app/repositories/user_repository.py`
- Değiştir: `Nova-AI-Backend/tests/conftest.py` ve **kayıt+giriş yapan tüm mevcut testler**
- Test: `Nova-AI-Backend/tests/test_auth.py` (genişletilir)

**Yapılacak**
- `register`: kullanıcıyı `is_verified=False` oluşturur, `enforce_email_quota` çağırır,
  `issue(..., VERIFY)` ile kod üretir ve arka planda mailler. Cevap bugünkü gibi 201 +
  `UserRead`. Mail gitmese de 201 döner. Zaten kayıtlı adreste bugünkü gibi 409 (yeni kod
  gönderilmez).
- `login`: şifre doğrulandıktan **sonra**, `is_blocked` kontrolünün yanında
  `if not user.is_verified: raise EmailNotVerifiedError()`. Sıra önemlidir: şifreden önce
  kontrol etmek, adresin kayıtlı olduğunu e-posta tahmin edene söyler.
- `POST /auth/verify-email` `{email, code}` → `VerifyEmailRequest`. Kodu doğrular,
  `UserRepository.set_verified(user)` çağırır, **204** döner, token döndürmez. Adres
  kayıtlı değilse veya hesap zaten doğrulanmışsa cevap **400 `INVALID_CODE`**'tur, 404
  değil: 404 hangi adreslerin kayıtlı olduğunu sızdırır.
- `POST /auth/resend-verification` `{email}` → hesap yoksa veya zaten doğrulanmışsa bile
  **her zaman 204**; mail yalnızca gerçekten doğrulanmamış hesap varsa gider.
  `enforce_email_quota`, hesabın varlığı **kontrol edilmeden önce** çağrılır.
- Her iki yeni uç nokta mevcut `_AUTH_RATE_LIMIT` bağımlılığını da alır.
- `UserRepository.set_verified(user: User) -> User`.
- **Mevcut test paketi onarılır:** kayıt olup hemen giriş yapan testler artık 403 alacak.
  `tests/conftest.py` içindeki kayıt yardımcısı, kullanıcıyı mevcut `set_user_field`
  yardımcısıyla doğrulanmış işaretleyecek şekilde güncellenir — her teste tek tek kod
  doğrulatma.

**Kabul kriteri**
- Yeni testler: doğrulanmamış hesapta doğru şifreyle girişin 403 + `EMAIL_NOT_VERIFIED`
  vermesi ve token üretmemesi; doğrulamadan sonra girişin çalışması; `verify-email`in token
  döndürmemesi; var olmayan adrese `resend-verification`in 204 dönmesi; doğrulanmış hesaba
  `resend-verification`in 204 dönüp mail göndermemesi (sahte göndericiden doğrulanır);
  var olmayan adrese `verify-email`in 400 `INVALID_CODE` vermesi (404 değil);
  yanlış şifre + doğrulanmamış hesapta cevabın "geçersiz kimlik" olması (yani doğrulanmamışlık
  bilgisi şifre bilinmeden sızmaması).
- `python -m pytest -q` **tamamı** yeşil (mevcut testler dahil).

---

## Aşama 4 — Şifremi unuttum ve oturum düşürme ✅ `[backend]` **(riskli)**

**Dosyalar**
- Değiştir: `app/api/auth.py`, `app/services/auth_service.py`, `app/schemas/auth.py`,
  `app/repositories/user_repository.py`, `app/core/dependencies.py`
- Test: `Nova-AI-Backend/tests/test_password_reset.py`

**Yapılacak**
- `POST /auth/forgot-password` `{email}` — her zaman 204. `enforce_email_quota` varlık
  kontrolünden önce. Hesap varsa `issue(..., RESET)` ve mail.
- Her iki uç nokta da mevcut `_AUTH_RATE_LIMIT` bağımlılığını alır (IP başına sınır).
- Var olmayan adresle `reset-password` çağrısı 400 `INVALID_CODE` döner, 404 değil.
- `POST /auth/reset-password` `{email, code, new_password}` — kodu doğrular, şifreyi
  değiştirir, **hesabı doğrulanmış sayar**, diğer oturumları düşürür, 204 döner.
  `new_password` doğrulaması `RegisterRequest` ile aynı: `min_length=8, max_length=128`.
- `UserRepository.update_password(user, password_hash) -> User`: şifreyi ve
  `password_changed_at`ı birlikte yazar. Değer **uygulama saatinden** ve **tam saniyeye
  yuvarlanarak** üretilir (`datetime.now(timezone.utc).replace(microsecond=0)`), veritabanı
  saatinden değil — `iat` de tam saniyedir ve iki saat kaynağını karıştırmak aynı saniyedeki
  geçerli bir token'ı yanlış değerlendirir.
- Oturum düşürme kontrolü **iki yerde**: `AuthService.refresh` ve
  `core/dependencies.get_current_user`. Token'ın `iat` değeri `password_changed_at`tan
  küçükse `UnauthorizedError`. `password_changed_at` `NULL` ise kontrol atlanır.
  Erişim token'ları 24 saat yaşadığı için tek bir yerde kontrol yetmez.

**Kabul kriteri**
- Yeni testler: var olmayan adrese `forgot-password` → 204; geçerli kodla sıfırlamanın yeni
  şifreyle girişi mümkün kılması; eski şifrenin artık çalışmaması; sıfırlamadan **önce**
  alınmış bir erişim token'ının korumalı uç noktada 401 alması; aynı token'la `refresh`in
  401 alması; doğrulanmamış bir hesabın sıfırlama sonrası giriş yapabilmesi (hesap
  doğrulanmış sayılır); 8 karakterden kısa yeni şifrenin 422 ile reddi; var olmayan
  adresle `reset-password`in 400 `INVALID_CODE` vermesi (404 değil).
- `python -m pytest -q` tamamı yeşil.

---

## Aşama 5 — Oturum içi şifre değiştirme ve ortak kod uç noktası ✅ `[backend]`

**Dosyalar**
- Değiştir: `Nova-AI-Backend/app/api/users.py`, `app/services/account_service.py`,
  `app/schemas/account.py`
- Test: `Nova-AI-Backend/tests/test_password_change.py`

**Yapılacak**
- `POST /users/me/code` `{purpose}` (kimlik doğrulamalı) — `purpose` ∈ `password | delete`
  (Pydantic ile kısıtlanır; başka değer 422). Oturumdaki kullanıcının adresine kod yollar,
  204. Adres başına kota burada da geçerli.
- `PUT /users/me/password` `{current_password, code, new_password}` — mevcut şifreyi **ve**
  `PASSWORD` amaçlı kodu doğrular, şifreyi `update_password` ile değiştirir (diğer oturumlar
  düşer) ve **bu oturum için yeni bir token çifti** döner (`TokenResponse`). Yeni token'lar
  `password_changed_at` yazıldıktan **sonra** üretilir, yoksa kendi kendini geçersiz kılar.
- Yanlış mevcut şifre → `InvalidPasswordError` (400). **401 değil.**

**Kabul kriteri**
- Yeni testler: başarılı değişimden sonra dönen yeni token'la korumalı uç noktanın
  çalışması; değişimden önceki token'ın 401 alması; yanlış mevcut şifrenin 400 +
  `INVALID_PASSWORD` vermesi (401 değil); yanlış kodun 400 + `INVALID_CODE` vermesi;
  kod istenmeden yapılan değişim denemesinin 400 vermesi; `purpose: "verify"` ile
  `/users/me/code` çağrısının 422 alması.
- `python -m pytest -q` tamamı yeşil.

---

## Aşama 6 — E-posta adresini değiştirme ✅ `[backend]`

**Dosyalar**
- Değiştir: `app/api/users.py`, `app/services/account_service.py`, `app/schemas/account.py`,
  `app/repositories/user_repository.py`
- Test: `Nova-AI-Backend/tests/test_email_change.py`

**Yapılacak**
- `POST /users/me/email/request-code` `{new_email, current_password}` — mevcut şifreyi
  doğrular; `new_email` başka bir hesapta kayıtlıysa `ConflictError` (409); kodu
  `issue(..., EMAIL_CHANGE, payload={"new_email": new_email})` ile üretip **yeni adrese**
  yollar; 204. Yeni adres küçük harfe çevrilerek saklanır (mevcut `create` deseni).
- `PUT /users/me/email` `{code}` — kodu doğrular, `payload["new_email"]`i alır,
  `UserRepository.update_email` ile adresi değiştirir, `is_verified` true kalır, **eski
  adrese** bilgilendirme maili yollar ve güncellenmiş `UserRead` döner.
- Kullanıcı kendi mevcut adresini `new_email` olarak verirse, benzersizlik kontrolü kendi
  hesabını bulur ve cevap 409 olur. Bu kabul edilen davranıştır; özel durum yazma.
- `update_email`, benzersizlik indeksinin reddini `UserRepository.create`'teki mevcut desenle
  aynı şekilde yakalar: `IntegrityError` → `rollback` → `ConflictError`. (İki hesabın aynı
  yeni adresi aynı anda onaylaması.)

**Kabul kriteri**
- Yeni testler: başarılı değişimden sonra `GET /users/me`in yeni adresi döndürmesi ve yeni
  adresle giriş yapılabilmesi; eski adresle girişin artık başarısız olması; yanlış mevcut
  şifrenin 400 `INVALID_PASSWORD` vermesi; başkasına ait adresin 409 vermesi; kodun **yeni**
  adrese gittiğinin ve bilgilendirme mailinin **eski** adrese gittiğinin sahte göndericiden
  doğrulanması; `EMAIL_CHANGE` kodunun `PASSWORD` amacında çalışmaması; kullanıcının kendi
  mevcut adresini vermesinin 409 ile reddi (500 değil).
- `python -m pytest -q` tamamı yeşil.

---

## Aşama 7 — 2FA (mail kodu) ✅ `[backend]` **(riskli)**

**Dosyalar**
- Değiştir: `app/api/auth.py`, `app/api/users.py`, `app/services/auth_service.py`,
  `app/services/account_service.py`, `app/schemas/auth.py`, `app/schemas/account.py`,
  `app/repositories/user_repository.py`
- Test: `Nova-AI-Backend/tests/test_twofa.py`

**Yapılacak**
- `LoginResponse`: `access_token: str | None = None`, `refresh_token: str | None = None`,
  `token_type: str = "bearer"`, `twofa_required: bool = False`. `/auth/login`in
  `response_model`ü bu olur. 2FA kapalıyken cevap bugünkü şekli taşır.
- `login`, 2FA açıkken token üretmez: `issue(..., LOGIN)` + mail, cevap **200** ve
  `{"twofa_required": true}`. Hata **değildir**, 4xx dönme.
- `POST /auth/verify-2fa` `{email, code}` — `LOGIN` amaçlı kodu doğrular ve `TokenResponse`
  döner. Şifre tekrar istenmez (kodun varlığı şifrenin doğru girildiğinin kanıtıdır).
  Bu uç nokta da `is_blocked` ve `is_verified` kontrollerinden geçer ve mevcut
  `_AUTH_RATE_LIMIT` bağımlılığını alır.
- `PUT /users/me/2fa` `{enabled, current_password}` — her iki yön de mevcut şifreyi ister.
  `UserRepository.set_twofa(user, enabled)`. Güncellenmiş `UserRead` döner.
- `DELETE /users/me`: `DeleteAccountRequest`e `code: str | None = None` eklenir.
  `is_twofa_active` açıksa `DELETE` amaçlı kod doğrulanır; kapalıysa bugünkü gibi yalnızca
  şifre. Kod gerekli ve yoksa/yanlışsa 400 `INVALID_CODE`.

**Kabul kriteri**
- Yeni testler: 2FA açıkken girişin token **vermemesi** ve `twofa_required: true` dönmesi
  (200 ile); `verify-2fa`nın geçerli kodla token vermesi; yanlış kodun 400 vermesi; 2FA
  kapalıyken giriş cevabının eskisiyle aynı kalması; 2FA açıkken kodsuz hesap silme
  denemesinin 400 alması ve hesabın **silinmemiş** olması; 2FA kapatmanın yanlış şifreyle
  400 alması; doğrulanmamış hesapta 2FA açık olsa bile girişin hâlâ 403
  `EMAIL_NOT_VERIFIED` vermesi (kontrol sırası bozulmamalı); askıya alınmış hesabın
  `verify-2fa` çağrısının 403 `ACCOUNT_BLOCKED` alması.
- `python -m pytest -q` tamamı yeşil.

---

## Aşama 8 — Bildirim mailleri ✅ `[backend]`

**Dosyalar**
- Değiştir: `app/api/auth.py`, `app/api/users.py`, `app/services/auth_service.py`,
  `app/services/account_service.py`
- Test: `Nova-AI-Backend/tests/test_mail_notifications.py`

**Yapılacak**
- **Giriş bildirimi:** her başarılı girişte hesabın adresine, IP ve zaman bilgisiyle. IP
  `app/core/limiter.py` içindeki `client_ip(request)` ile okunur (Aşama 2'de dışa açıldı);
  `X-Forwarded-For` kullanılmaz. Uç nokta `Request` nesnesini servise geçirir.
  - 2FA açık kullanıcıda bildirim `login` adımında **değil**, `verify-2fa` token ürettiğinde
    gider.
  - `POST /auth/refresh` bildirim üretmez.
- **Şifre değişti bildirimi:** hem `PUT /users/me/password` hem `POST /auth/reset-password`
  sonrası, hesabın adresine.
- **E-posta değişti bildirimi:** Aşama 6'da eklendi; burada yalnızca testle doğrulanır.

**Kabul kriteri**
- Yeni testler: başarılı girişte tam bir bildirim maili gittiği ve gövdesinde test isteğinin
  IP'sinin geçtiği; `refresh`te bildirim gitmediği; 2FA açıkken `login` adımında bildirim
  gitmediği ama `verify-2fa` sonrası gittiği; şifre değişiminde ve şifre sıfırlamasında
  bildirim gittiği; başarısız giriş denemesinde hiç bildirim gitmediği.
- Hiçbir bildirim mailinin gövdesinde kod geçmediği.
- `python -m pytest -q` tamamı yeşil.

---

## Aşama 9 — API istemcisi ve hata biçimi ✅ `[frontend]`

**Dosyalar**
- Değiştir: `Nova-AI-Frontend/src/lib/api.ts`, `src/types/api.ts`

**Yapılacak**
- `ApiErrorShape`'e `error?: string` alanı eklenir ve `normalizeError` bunu doldurur.
- 403 kontrolü **durum koduna değil** `response.data.error === "ACCOUNT_BLOCKED"` değerine
  bakar. Bu düzeltme **üç yerde** yapılır: yanıt interceptor'ı, `refreshAccessToken` içindeki
  403 dalı ve `store/useAppStore.ts` içindeki `init()` açılış kontrolü. Üçü de bugün durum
  koduna bakıyor ve bu yüzden doğrulanmamış kullanıcı yanlış ekranı görürdü.
- `normalizeError`: `EMAIL_NOT_VERIFIED` ve `INVALID_CODE` için anlaşılır mesajlar; 403'ün
  "hesabınız askıya alındı" mesajı yalnızca `ACCOUNT_BLOCKED` için kalır.
- `AUTH_ENDPOINTS` listesine yeni kimlik doğrulamasız uç noktalar eklenir:
  `/auth/verify-email`, `/auth/resend-verification`, `/auth/forgot-password`,
  `/auth/reset-password`, `/auth/verify-2fa`.
- `types/api.ts` içindeki `UserRead`'e `is_verified` ve `is_twofa_active` eklenir;
  `TokenResponse`in yanına `LoginResponse` tipi (opsiyonel token'lar + `twofa_required`).

**Kabul kriteri**
- `npm run build` hatasız.
- Başkasının sohbetine erişim denemesinin (403 `forbidden`) artık askıya alma ekranını
  açmadığı elle doğrulanır.

---

## Aşama 10 — Doğrulama ekranı ve yönlendirmeler ✅ `[frontend]`

**Dosyalar**
- Oluştur: `Nova-AI-Frontend/src/pages/VerifyEmailPage.tsx`
- Değiştir: `src/App.tsx`, `src/pages/RegisterPage.tsx`, `src/pages/LoginPage.tsx`,
  `src/store/useAppStore.ts`

**Yapılacak**
- `/verify` rotası (korumasız). E-posta adresi router state'i ile taşınır; state yoksa
  kullanıcıdan istenir.
- 8 hane kod girişi, gönder düğmesi, "tekrar gönder" (60 saniyelik geri sayım, sayım bitmeden
  pasif).
- `RegisterPage`: başarıda `/login` yerine `/verify`e gider, e-postayı taşıyarak.
- `LoginPage`: `EMAIL_NOT_VERIFIED` hatasında `/verify`e yönlendirir, e-postayı taşıyarak.
- Doğrulama başarılı olunca `/login`e gider (uç nokta token döndürmüyor).
- Store eylemleri: `verifyEmail(email, code)`, `resendVerification(email)`.

**Kabul kriteri**
- `npm run build` hatasız.
- Elle: doğrulanmamış hesapla giriş denemesi → doğrulama ekranı (askıya alma ekranı **değil**).

---

## Aşama 11 — Şifremi unuttum ekranı ✅ `[frontend]`

**Dosyalar**
- Oluştur: `Nova-AI-Frontend/src/pages/ForgotPasswordPage.tsx`
- Değiştir: `src/App.tsx`, `src/pages/LoginPage.tsx`, `src/store/useAppStore.ts`

**Yapılacak**
- `/forgot-password` rotası (korumasız), tek sayfada iki adım: adres → kod + yeni şifre.
- `LoginPage`'e "Şifremi unuttum" bağlantısı.
- Birinci adım her zaman başarı mesajı gösterir (uç nokta hesabın varlığını söylemez).
- Başarılı sıfırlamadan sonra `/login`e gider.
- Store eylemleri: `forgotPassword(email)`, `resetPassword(email, code, newPassword)`.

**Kabul kriteri**
- `npm run build` hatasız.
- Elle: var olmayan bir adresle birinci adımın yine de başarı mesajı göstermesi.

---

## Aşama 12 — 2FA giriş ekranı ✅ `[frontend]`

**Dosyalar**
- Oluştur: `Nova-AI-Frontend/src/pages/TwoFactorPage.tsx`
- Değiştir: `src/App.tsx`, `src/store/useAppStore.ts`

**Yapılacak**
- `/login/2fa` rotası (korumasız). E-posta router state'i ile taşınır.
- `login` eylemi artık `twofa_required` bayrağına bakar: true ise token yazmaz ve bu ekrana
  yönlendirir; false ise bugünkü gibi token'ları yazıp içeri alır.
- Store eylemi: `verifyTwoFactor(email, code)` → dönen token çiftini `tokenStorage.set` ile
  yazar ve kullanıcıyı yükler.

**Kabul kriteri**
- `npm run build` hatasız.
- Elle: 2FA açık hesapla giriş → kod ekranı; doğru kod → içeri girer.

---

## Aşama 13 — Ayarlar: şifre, e-posta, 2FA ve silme ✅ `[frontend]`

**Dosyalar**
- Değiştir: `Nova-AI-Frontend/src/pages/SettingsPage.tsx`, `src/store/useAppStore.ts`

**Yapılacak**
- **Şifre değiştirme bölümü:** "kod gönder" → mevcut şifre + kod + yeni şifre. Dönen yeni
  token çifti `tokenStorage.set` ile yazılır (yoksa kullanıcı kendi oturumundan düşer).
- **E-posta değiştirme bölümü:** yeni adres + mevcut şifre → "kod gönder" (kod **yeni**
  adrese gider) → kod ile onay. Başarıda store'daki kullanıcı güncellenir.
- **2FA anahtarı:** açma/kapama, her iki yön de mevcut şifre ister. Durum
  `user.is_twofa_active`tan okunur.
- **Hesap silme:** mevcut akışa, `user.is_twofa_active` açıkken "kod gönder" adımı ve kod
  alanı eklenir.
- Store eylemleri: `requestAccountCode(purpose)`, `changePassword(...)`,
  `requestEmailChange(newEmail, currentPassword)`, `confirmEmailChange(code)`,
  `setTwoFactor(enabled, currentPassword)`.

**Kabul kriteri**
- `npm run build` hatasız.
- Elle: dört akışın da uçtan uca çalışması; şifre değişiminden sonra kullanıcının oturumda
  kalması.

---

## Kararlar

Şartnamede gerekçeleriyle yazılı olanların kısa listesi. Bunlar **yeniden açılmaz**:

1. Doğrulanmamış hesap giriş yapamaz; uyarıyla kullandırma seçeneği elendi.
2. Kodlar 8 hane (sıfırlama akışındaki kaba kuvvet matematiği yüzünden), hepsi aynı uzunlukta.
3. Kodlar Redis'te, HMAC'li, 10 dakika, 5 deneme, tek kullanımlık.
4. Mail Brevo HTTP API ile (Render ücretsiz planda SMTP portları kapalı).
5. E-posta değişiminde yalnızca yeni adrese kod; eski adres sonradan bilgilendirilir. Bilinen
   açık kullanıcı kararıyla kabul edildi (şartname, "E-posta adresini değiştirme").
6. 2FA yalnızca mail kodu; yalnızca giriş ve hesap silmede devreye girer.
7. Giriş bildirimi her girişte gider; Brevo ücretsiz planın 300/gün sınırı kullanıcı
   tarafından kabul edildi.
8. Migration mevcut satırları doğrulanmış sayar.
9. `verify-email` ve `reset-password` token döndürmez; kullanıcı normal girişten geçer.
10. Yeni uç noktalar kullanıcı hatasında 400 döner, asla 401.

## Açık ön koşullar (kod dışı, kullanıcıya ait)

- Render'daki `ENVIRONMENT` değeri doğrulanmadı. `development` ise üretimde mail gitmez.
- Brevo'da `MAIL_FROM_EMAIL` için doğrulanmış gönderen gerekiyor.
- Yayın sırası: frontend backend'den önce.

## İlerleme günlüğü

### 2026-12-29 — Plan hazırlandı
Tasarım dokümanı ve bu plan yazıldı. Hiçbir aşamaya başlanmadı. Kod değişikliği yok.

### 2026-12-29 — Aşama 1
- Yapılanlar: `User`'a `is_verified` (default False / server_default true), `is_twofa_active`
  (False / false), `password_changed_at` (nullable, timezone) eklendi; migration 0006
  (revision `0006`, down `0005`); `UserRead`'e `is_verified`, `is_twofa_active` eklendi
  (zorunlu alanlar, varsayılansız).
- Dosyalar: `Nova-AI-Backend/app/models/user.py`, `app/schemas/user.py`,
  `alembic/versions/0006_add_email_verification_and_twofa.py`.
- Doğrulama: `python -m pytest -q` → PASSED (65 passed). Migration: yerel Postgres yok;
  0001-0005 SQLite'ta çalışmıyor (Postgres'e özgü check constraint). 0006 tek başına SQLite'ta
  `stamp 0005` sonrası upgrade/downgrade/upgrade → PASSED, mevcut satır `is_verified=1`,
  `is_twofa_active=0`, `password_changed_at=NULL` aldı. Gerçek Postgres'te `alembic upgrade head`
  → NOT RUN.
- Sapmalar ve notlar: yok. Not: testler SQLite'ta `create_all` ile şema kuruyor; yeni
  kullanıcılar `is_verified=False` ile oluşuyor; giriş kapısı Aşama 3'te eklenene kadar
  davranışa etkisi yok (65 test yeşil).

### 2026-12-29 — Aşama 2
- Yapılanlar: `VerificationCodeService` (issue/verify/enforce_email_quota, `CodePurpose`,
  `get_verification_code_service` bağımlılığı), `MailService` (Brevo HTTP, hata yutulur, dev+anahtarsız
  konsola basar) + `get_mail_service`; `EmailNotVerifiedError`/`InvalidCodeError`/`InvalidPasswordError`;
  `_client_ip` -> `client_ip`; config + env.example'a 3 Brevo anahtarı; `main.check_mail_config`
  lifespan'da çağrılır; conftest'te TTL'li sahte Redis (`advance(sn)`) ve `FakeMailService`
  (`client.fake_mail.sent`, `client.fake_cache`).
- Dosyalar: `app/services/verification_code_service.py`, `app/services/mail_service.py`,
  `app/config.py`, `env.example`, `app/core/exceptions.py`, `app/core/limiter.py`, `app/main.py`,
  `tests/conftest.py`, `tests/test_verification_codes.py` (yeni, 13 test),
  `tests/test_concurrency_and_limits.py` (yalnızca `client_ip` yeniden adlandırması).
- Doğrulama: `python -m pytest -q` -> PASSED (78 passed). Gerçek Brevo çağrısı -> NOT RUN (kural gereği);
  `MailService.send` HTTP yolu için test yok.
- Sapmalar ve notlar: (1) Sahte `delete` artık sayaçları da siliyor (deneme sayacı silinebilsin diye).
  (2) 5. yanlış denemede kod silinir (`attempts >= 5`). (3) Redis `increment_with_expiry` hata verirse 0
  döner (fail open): bu durumda kota ve deneme sınırı çalışmaz; kod okuması yine kapalı tarafa düşer.
  (4) HMAC `purpose:user_id:code` üzerinden alınır. (5) Mail metinleri Türkçe. (6) Servisler
  `get_verification_code_service` ile enjekte edilecek; Aşama 3 bunu kullanabilir.
  (7) `send_login_notice(to, ip, when: datetime)` imzası.

### 2026-12-29 — Aşama 3
- Yapılanlar: `register` artık doğrulanmamış kullanıcı açar, adres kotasını uygular, VERIFY kodu üretip
  `BackgroundTasks` ile mailler (kod yazımı doğrulanamazsa loglanır, yine 201). `login` şifre ve
  `is_blocked` sonrası `EmailNotVerifiedError` (403) atar. Yeni: `POST /auth/verify-email` (204, token yok;
  bilinmeyen adres/zaten doğrulanmış -> 400 INVALID_CODE), `POST /auth/resend-verification` (her zaman 204,
  kota varlık kontrolünden önce). `UserRepository.set_verified`. `AuthService` ctor'a `codes` ve `mail` eklendi;
  `register`/`resend_verification` `background: BackgroundTasks` alır.
- Dosyalar: `app/api/auth.py`, `app/services/auth_service.py`, `app/schemas/auth.py`,
  `app/repositories/user_repository.py`, `tests/conftest.py` (`register_verified` yardımcısı),
  `tests/test_auth.py` (+9 test; `_register` artık doğrulanmış kaydeder, `_register_unverified` eklendi),
  `tests/test_chat.py`, `tests/test_account.py`.
- Doğrulama: `python -m pytest -q` -> PASSED (87 passed).
- Sapmalar ve notlar: (1) conftest'te önceden kayıt yardımcısı yoktu; `register_verified` eklendi, test_auth._register
  ve test_chat._auth_headers onu kullanıyor. (2) Kayıt adres kotasını (1/dk) tükettiği için aynı adresle hemen
  tekrar kayıt/resend yapan testler `client.fake_cache.advance(61)` kullanır (test_account silme sonrası kayıt dahil).
  (3) Kota, mevcut-adres 409 kontrolünden sonra çalışır. (4) 403 EMAIL_NOT_VERIFIED yalnızca doğru şifre sonrası.

## Sıradaki adım (güncel)
- Aşama 1-13 tamamlandı. Kalan: elle uçtan uca doğrulama (dört ayar akışı, 2FA girişi) ve yayın (frontend backend'den önce).

### 2026-12-29 — Debug
- BUG-001: `verify` deneme sayacını karşılaştırmadan önce artırıyor, sayaç 0 dönerse reddediyor, kodu `delete` dönüş değeriyle atomik tüketiyor (`verification_code_service.py`, `cache_service.delete` artık silinen anahtar sayısını döndürüyor, fake cache uyumlu).
- BUG-002: `issue` + mail gönderimi tek arka plan görevine taşındı (`auth_service._issue_and_send`), register ve resend için.
- TEST-001/002: eşzamanlılık, 409, verified verify-email, kod yazımı başarısızken 201 ve kota testleri eklendi.
- Doğrulama: `python -m pytest -q` -> 95 passed.

### 2026-12-29 — Aşama 4
- Yapılanlar: `POST /auth/forgot-password` (her zaman 204, kota varlık kontrolünden önce, issue+mail arka planda) ve `POST /auth/reset-password` (bilinmeyen adres/yanlış kod 400 INVALID_CODE; şifreyi değiştirir, doğrulanmamış hesabı doğrulanmış sayar, 204). `UserRepository.update_password` (şifre + `password_changed_at`, uygulama saati, tam saniye). `core/jwt.issued_before(payload, changed_at)`; kontrol `get_current_user` ve `AuthService.refresh` içinde. `_issue_and_send` artık `purpose` alır (Aşama 7/8 de kullanabilir).
- Dosyalar: `app/api/auth.py`, `app/services/auth_service.py`, `app/schemas/auth.py`, `app/repositories/user_repository.py`, `app/core/dependencies.py`, `app/core/jwt.py`, `tests/test_password_reset.py` (yeni, 6 test).
- Doğrulama: `python -m pytest -q` -> PASSED (101 passed).
- Sapmalar ve notlar: (1) `issued_before` `jwt.py`'ye eklendi (iki yerde ortak). (2) Kontrol `iat < password_changed_at`; sıfırlamayla AYNI saniyede alınmış eski token geçerli kalır (şartname böyle). Testler bu yüzden 1.1 sn bekler. (3) SQLite tz'siz döner; `issued_before` naive değeri UTC sayar. (4) Sıfırlamada iki commit var (update_password, gerekirse set_verified).

### 2026-12-29 — Debug
- BUG-001: `login` bcrypt'ten sonra kullanıcıyı yeniden okuyor (`UserRepository.refresh`); `password_hash`/`password_changed_at` değiştiyse 401. Yarış testi `test_login_racing_a_reset_gets_no_tokens`. `refresh` akışında get_by_id ile token üretimi arasında await yok, ek okuma yapılmadı. Aşama 5 aynı deseni (önce snapshot, bcrypt, `repo.refresh`, karşılaştır) kullanabilir.
- BUG-002: `update_password(..., mark_verified=True)` ile reset tek commit (Aşama 4 sapma notu 4 artık geçersiz).
- SEC-001: bırakıldı.
- Doğrulama: `python -m pytest -q` -> 102 passed.

### 2026-12-29 — Aşama 5
- Yapılanlar: `POST /users/me/code` (`purpose` Literal `password|delete`, 204, `enforce_email_quota(user.email)`, issue+mail arka planda) ve `PUT /users/me/password` (mevcut şifre + PASSWORD kodu; `update_password`; yeni token çifti `TokenResponse`, `password_changed_at` yazıldıktan sonra üretilir). Mevcut şifre kontrolünde login'deki yarış deseni: bcrypt öncesi `(password_hash, password_changed_at)` snapshot, sonra `repo.refresh`, değiştiyse `InvalidPasswordError` (400). Sıra: şifre doğrula -> yarış kontrolü -> kod doğrula (yanlış şifre kod denemesi harcamaz).
- Dosyalar: `app/api/users.py`, `app/services/account_service.py` (ctor'a `codes`, `mail` eklendi), `app/schemas/account.py`, `tests/test_password_change.py` (yeni, 7 test).
- Doğrulama: `python -m pytest -q` -> PASSED (110 passed).
- Sapmalar ve notlar: (1) `AccountService._issue_and_send`, `AuthService._issue_and_send`'in kopyası (6 satır); Aşama 6/7 AccountService'te bunu kullanabilir (DELETE kodu da aynı yoldan gider, tüketimi Aşama 7). (2) Şifre değişikliği bildirim maili Aşama 8. (3) `delete_account` hâlâ yanlış şifrede 401 veriyor (mevcut davranış, Aşama 7 kapsamında değerlendirilebilir).

### 2026-12-29 — Aşama 6
- Yapılanlar: `POST /users/me/email/request-code` (şifre doğrula + yarış kontrolü, küçük harfe çevir, başkasında/kendi adresinde 409, kota YENİ adrese göre, `_issue_and_send(..., EMAIL_CHANGE, payload)` arka planda yeni adrese) ve `PUT /users/me/email` (kod doğrula, `update_email`, eski adrese `send_email_changed` arka planda, `UserRead` döner). `UserRepository.update_email` (IntegrityError -> rollback -> ConflictError). Şifre + yarış kontrolü `AccountService._check_current_password` yardımcısına çıkarıldı; `change_password` da onu kullanıyor. `_issue_and_send` isteğe bağlı `payload` alır.
- Dosyalar: `app/api/users.py`, `app/services/account_service.py`, `app/schemas/account.py`, `app/repositories/user_repository.py`, `tests/test_email_change.py` (yeni, 8 test).
- Doğrulama: `python -m pytest -q` -> PASSED (118 passed).
- Sapmalar ve notlar: (1) Sıra: şifre -> 409 kontrolü -> kota; 409 kotayı tüketmez. (2) 409 kontrolü kayıtlı adres sızdırır (kimliği doğrulanmış kullanıcıya, şartname böyle). (3) Başarıda token'lar geçerli kalır (e-posta değişimi oturum düşürmez). (4) Aşama 8 bildirimi (`send_email_changed`) burada eklendi; Aşama 8 yalnızca test eder.

### 2026-12-29 — Aşama 7
- Yapılanlar: `LoginResponse` (opsiyonel token'lar + `twofa_required`); `login` şifre -> yarış kontrolü -> is_blocked -> is_verified sonrası 2FA dalı: `enforce_email_quota` + arka planda LOGIN kodu, 200 `{"twofa_required": true}`. `POST /auth/verify-2fa` (rate limit; kod doğrulanır, sonra is_blocked/is_verified kontrolü, `TokenResponse`; bilinmeyen adres 400 INVALID_CODE). `PUT /users/me/2fa` (`_check_current_password`, `UserRepository.set_twofa`, `UserRead`). `DELETE /users/me` gövdesine `code`; `is_twofa_active` ise şifre doğrulandıktan SONRA DELETE kodu doğrulanır (yok/yanlış -> 400 INVALID_CODE); silme kod doğrulamadan sonra başlar.
- Dosyalar: `app/api/auth.py`, `app/api/users.py`, `app/services/auth_service.py`, `app/services/account_service.py`, `app/schemas/auth.py`, `app/schemas/account.py`, `app/repositories/user_repository.py`, `tests/test_twofa.py` (yeni, 15 test).
- Doğrulama: `python -m pytest -q` -> PASSED (133 passed).
- Sapmalar ve notlar: (1) `AuthService.login` artık `background` alır ve 2FA'da `None` döner. (2) `verify-2fa` kodu ÖNCE doğrular, blocked/verified kontrolü sonra: kodsuz biri bir adresin askıda olduğunu öğrenemez. (3) 2FA login kodu adres kotasını (1/dk) kullanır; kod isteyip hemen tekrar girişte 429 gelir. (4) DELETE'te yanlış şifre HÂLÂ 401 (değiştirilmedi); frontend `DELETE /users/me` 401'ini "oturum doldu" diye ele almamalı (sessiz refresh/çıkış tetiklememeli), yanlış şifre mesajı göstermeli. (5) Bekleyen LOGIN kodu şifre sıfırlamasıyla iptal edilmez (10 dk TTL, 5 deneme). (6) Hesap silme döngüsü konuşma başına commit eder (mevcut davranış); kod doğrulaması öncesinde olduğu için kod hatasında hiçbir şey silinmez.

### 2026-12-29 — Debug
- Düzeltilenler: BUG-001 login 2FA dalı paylaşılan adres kotasını tüketmiyor; ayrı `auth:quota:login:{email}` (1/dk), aşılınca mail atılmadan `twofa_required` döner. BUG-002/004 `VerificationCodeService.revoke_all(user_id)`: e-posta değişiminde, sıfırlamada ve oturum içi şifre değişiminde tüm bekleyen kodlar silinir. BUG-003 `/users/me` kod/şifre/2FA/silme/e-posta uç noktalarına kullanıcı başına 10/dk (`account`), kod isteyen ikisine ayrıca IP başına 10/dk. BUG-005 hesap silmede yanlış şifre 400 INVALID_PASSWORD (`_check_current_password`); Aşama 7 notları (3), (4), (5) artık geçersiz. BUG-007 Redis hata logunda anahtarın yalnızca ilk iki segmenti. BUG-006 bilerek bırakıldı (silmeden önce kod tüketimi).
- Dosyalar: `app/services/{auth,account,verification_code,cache}_service.py`, `app/api/users.py`, `tests/test_review_fixes.py` (yeni, 9 test), `tests/test_account.py`, `tests/test_twofa.py`.
- Doğrulama: `python -m pytest -q` -> PASSED (142 passed).

### 2026-12-29 — Debug
- Düzeltilenler: MED-001 login kotası aşılsa bile bekleyen LOGIN kodu yoksa yeni kod/mail üretilir (`VerificationCodeService.has_pending`); sessiz kalma yalnız "kota aşıldı VE bekleyen kod var" durumunda. LOW-001 Redis hata logunda `exc_info` kaldırıldı, `type(exc).__name__` loglanır (ResponseError mesajı e-posta taşıyabiliyordu). LOW-002 bilerek dokunulmadı.
- Dosyalar: `app/services/{auth,verification_code,cache}_service.py`, `tests/test_review_fixes.py` (+2 test).
- Doğrulama: `python -m pytest -q` -> PASSED (144 passed).

### 2026-12-29 — Aşama 8
- Yapılanlar: giriş bildirimi (`AuthService._notify_login`, `client_ip(request)` + UTC zaman; 2FA kapalıysa `login`'de, açıksa yalnızca `verify-2fa` token ürettiğinde; refresh/başarısız girişte yok). Şifre değişti bildirimi `AccountService.change_password` ve `AuthService.reset_password` sonrası. Tümü BackgroundTasks ile. E-posta değişti bildirimi (Aşama 6) testle doğrulandı.
- Dosyalar: `app/api/auth.py`, `app/api/users.py`, `app/services/auth_service.py`, `app/services/account_service.py`, `tests/test_mail_notifications.py` (yeni, 8 test), `tests/test_review_fixes.py` (bir sayım assert'i yalnızca kod maillerini sayacak şekilde düzeltildi).
- Doğrulama: `python -m pytest -q` -> PASSED (152 passed).
- Sapmalar ve notlar: servis imzaları değişti: `login(..., background, request)`, `verify_2fa(email, code, background, request)`, `reset_password(..., background)`, `change_password(..., background)`. Bildirimler yalnızca ilgili işlem commit edildikten sonra kuyruğa eklenir.


### 2026-12-29 — Debug

HIGH-001: mail konsol istisnası yalnızca ENVIRONMENT açıkça verilmişse (`Settings.dev_mail_console`; `check_mail_config` ve `MailService.send`). MED-001: 2FA giriş kodu için saatlik 5 mail sınırı (`auth:quota:login:1h:{email}`, yalnızca mail gidecekken sayılır). LOW-001: gerçek `MailService.send` için MockTransport testleri (`tests/test_mail_service_http.py`). LOW-002: ACCOUNT_BLOCKED / EMAIL_NOT_VERIFIED girişlerinde mail gönderilmediği testi. Doğrulama: `python -m pytest -q` → 161 passed.

### 2026-12-29 — Debug

MED-002: saatlik 2FA kod sınırı aşıldığında bekleyen kod yoksa `/auth/login` artık 429 (`RateLimitError`) döner (bekleyen kod varsa sessiz 200 aynı); `reset_password` ve `change_password` başarıdan sonra `auth:quota:login:{email}` ve `auth:quota:login:1h:{email}` sayaçlarını siler (anahtarlar `cache_service.login_quota_keys`). LOW-003: sınır aşıldı + bekleyen kod yolu ve iki kilit açma yolu için testler (`tests/test_review_fixes.py`; eski saatlik sınır testi 429'a göre güncellendi). Doğrulama: `python -m pytest -q` → 164 passed.

### 2026-12-29 — Aşama 9
- Yapılanlar: `ApiErrorShape.error`; `normalizeError` backend `error` kodunu doldurur, `EMAIL_NOT_VERIFIED` / `INVALID_CODE` için mesajlar, 403 "askıya alındı" mesajı yalnızca `ACCOUNT_BLOCKED`. Yeni `isAccountBlocked(err)` yardımcısı (`api.ts`, dışa açık); interceptor 403 dalı ve `refreshAccessToken` onu kullanır; `useAppStore.init()` `normalized.error === "ACCOUNT_BLOCKED"` kontrol eder. `AUTH_ENDPOINTS`'e 5 yeni uç nokta. `UserRead`'e `is_verified`, `is_twofa_active`; `LoginResponse` tipi.
- Dosyalar: `Nova-AI-Frontend/src/lib/api.ts`, `src/types/api.ts`, `src/store/useAppStore.ts`.
- Doğrulama: `npm run build` -> PASSED (önce `npm install` gerekti). Elle 403 `forbidden` kontrolü -> NOT RUN (kodla sağlandı: yalnızca ACCOUNT_BLOCKED askıya alma ekranını açar).
- Sapmalar ve notlar: backend hata gövdesi `{success, message, error}`; hata kodu `error` alanında. Mesajlar projenin mevcut diline uyup İngilizce. `DELETE /users/me` yanlış şifre artık 400 INVALID_PASSWORD, sunucu mesajı gösterilir. 429 `rate_limited` genel "Too many requests" mesajına düşer. `login` store eylemi hâlâ `LoginResponse`'u işlemiyor (Aşama 12).

### 2026-12-29 — Aşama 10
- Yapılanlar: `/verify` rotası (korumasız, `VerifyEmailPage`): e-posta router state'inden gelir, yoksa girdi alanı gösterilir; 8 haneli kod (yalnızca rakam), "Verify Email", 60 sn geri sayımlı "Resend code" (state ile gelindiyse sayım açılışta başlar, kayıt/giriş zaten kod göndermiş olur). Başarıda `/login`e gider. `RegisterPage` başarıda 1200 ms sonra `/verify`e (e-posta state'te). `LoginPage` `error === "EMAIL_NOT_VERIFIED"` ise `/verify`e yönlendirir. Store: `verifyEmail`, `resendVerification`.
- Dosyalar: `Nova-AI-Frontend/src/pages/VerifyEmailPage.tsx` (yeni), `src/App.tsx`, `src/pages/RegisterPage.tsx`, `src/pages/LoginPage.tsx`, `src/store/useAppStore.ts`.
- Doğrulama: `npm run build` -> PASSED. Elle doğrulanmamış giriş akışı -> NOT RUN (kodla sağlandı).
- Sapmalar ve notlar: Resend başarı mesajı hesabın varlığını açığa vermemek için nötr ("If this address needs verification..."). Girişten gelindiğinde sayım da 60 sn başlar (kod giriş denemesinde gönderilmiş olmayabilir; kullanıcı 60 sn bekleyebilir). 429 genel "Too many requests" mesajına düşer. `tsconfig.tsbuildinfo` build ile yeniden yazıldı (zaten değişikliklerdeydi).

### 2026-12-29 — Aşama 11
- Yapılanlar: `/forgot-password` rotası (korumasız, `ForgotPasswordPage`): adım 1 e-posta -> `forgotPassword` (her zaman nötr başarı mesajı), adım 2 8 haneli kod + yeni şifre (min 8, göster/gizle) -> `resetPassword` (`new_password` alanı); başarıda `/login`e gider. 400 INVALID_CODE / 422 / 429 sunucu/normalize mesajıyla gösterilir. `LoginPage`'e "Forgot password?" bağlantısı. Store: `forgotPassword`, `resetPassword`.
- Aşama 10 düzeltmesi: `RegisterPage` `/verify`e `{ email, fromRegister: true }` gönderir. `VerifyEmailPage` geri sayımı yalnızca `fromRegister` ise 60 sn başlatır; girişten gelindiğinde "Resend code" hemen aktif, ipucu ("Your email isn't verified yet. Click Resend code to get a new code.") ve başlık metni farklı.
- Dosyalar: `Nova-AI-Frontend/src/pages/ForgotPasswordPage.tsx` (yeni), `src/App.tsx`, `src/pages/LoginPage.tsx`, `src/pages/RegisterPage.tsx`, `src/pages/VerifyEmailPage.tsx`, `src/store/useAppStore.ts`.
- Doğrulama: `npm run build` -> PASSED. Elle akış -> NOT RUN.
- Sapmalar ve notlar: Adım 2'de yeniden kod isteme için "Use a different email or resend code" düğmesi adım 1'e döner (ayrı geri sayım yok; backend rate limit korur).

### 2026-12-29 — Aşama 12
- Yapılanlar: `/login/2fa` rotası (korumasız, `TwoFactorPage`): 8 haneli kod -> `verifyTwoFactor` -> token yazılır, kullanıcı yüklenir, `from` yoluna (yoksa `/`) gider. E-posta router state ile gelir; yoksa `/login`e yönlendirir. `login` artık `Promise<boolean>` döner (true = 2FA gerekli, token yazılmaz); `LoginPage` true ise `/login/2fa`ya gider. Token yazma + kullanıcı/sohbet yükleme `startSession` eylemine çıkarıldı (login ve 2FA ortak). 400 INVALID_CODE, 403, 429 mesajları sunucu/normalize mesajıyla gösterilir; EMAIL_NOT_VERIFIED `/verify`e yönlendirir. "Back to Sign In" bağlantısı var.
- Dosyalar: `Nova-AI-Frontend/src/pages/TwoFactorPage.tsx` (yeni), `src/App.tsx`, `src/pages/LoginPage.tsx`, `src/store/useAppStore.ts`.
- Doğrulama: `npm run build` -> PASSED. Elle akış -> NOT RUN.
- Sapmalar ve notlar: Kodu yeniden gönder düğmesi yok (şartnamede istenmedi); kod gelmezse kullanıcı girişi baştan dener. Sayfa yenilenirse state kaybolur ve `/login`e döner.

### 2026-12-29 — Aşama 13
- Yapılanlar: Ayarlar'a "Security" bölümü (şifre değiştirme: kod gönder -> mevcut şifre + kod + yeni şifre; e-posta değiştirme: yeni adres + şifre -> kod yeni adrese -> onay; 2FA aç/kapa, her iki yön şifre ister, durum `user.is_twofa_active`). Hesap silme modalına `is_twofa_active` iken "Send code" + kod alanı; `deleteAccount(password, code?)`. Store: `requestAccountCode`, `changePassword` (dönen token çifti `tokenStorage.set` ile yazılır, oturum düşmez), `requestEmailChange`, `confirmEmailChange` (user güncellenir), `setTwoFactor` (user güncellenir). Hata mesajları `normalizeError`dan (400 INVALID_PASSWORD/INVALID_CODE, 429, 422) gösterilir; 'oturum doldu' yok.
- Dosyalar: `Nova-AI-Frontend/src/pages/SettingsPage.tsx`, `src/store/useAppStore.ts`.
- Doğrulama: `npm run build` -> PASSED. Elle akışlar -> NOT RUN.
- Sapmalar ve notlar: Güvenlik kartları SettingsPage içinde (`SecuritySection`, `useAction`, `Field`); ayrı dosya açılmadı. Yeni şifre <8 karakterse istemci tarafında engellenir. Test altyapısı yok, test eklenmedi.

### 2026-12-29 — Debug
Frontend code-review: LOW-001 Ayarlar'da şifre/e-posta onayı ve hesap silme kod uzunluğu 8 değilse istek atılmaz. LOW-002 e-posta kod adımına "Change address" düğmesi. LOW-003 `/verify` e-posta boşken gönderilmez. LOW-004 silme modalı açılırken `/users/me` tazelenir. LOW-005 resend 429'da da geri sayım başlar. Nit: App.tsx boşluk, `login` yalnızca `twofa_required`a bakar (token yoksa hata), `Nova-AI-Frontend/.gitignore` (`.ts-build/`). Dosyalar: `SettingsPage.tsx`, `VerifyEmailPage.tsx`, `App.tsx`, `useAppStore.ts`, `.gitignore`. Doğrulama: `npm run build` PASSED.

### 2026-12-29 — Debug (güvenlik)
SEC-06: `Settings.is_development` (açık ENVIRONMENT=development); loglama seviyesi ve /docs buna bağlandı, groq/httpcore INFO. SEC-10: `CacheService` tüm Redis log satırlarında yalnızca anahtar öneki + hata tipi. SEC-03: oturum içi kod isteği `auth:quota:user:{id}` kovasında (`enforce_user_quota`). SEC-07: 2FA aç/kapa bildirim maili (`send_twofa_changed`). Dosyalar: config.py, core/logging.py, main.py, cache_service.py, verification_code_service.py, account_service.py, mail_service.py, api/users.py, tests/test_review_fixes.py. Tam pytest yeşil (bir koşuda mevcut test_mail_notifications'taki rastgele e-posta/rakam regex'i flaky çıktı). Bırakılanlar: SEC-01, 02, 04, 05, 08, 09.

### 2026-12-29 — Debug (son review)
CR-01: `request_email_change` artık kullanıcı kovasını da tüketiyor (`enforce_user_quota`, 409 kontrolünden sonra). CR-02: `set_twofa` durum aynıysa mail/yazım yapmadan döner. CR-03: kullanıcı kovası 429 mesajı nötr ("Too many code requests. Try again later."). CR-04: `main.docs_urls(settings)` saf fonksiyon, iki dal test edildi. Flaky: `unique_email` rakamsız, `assert_no_code_in_notices` (conftest) gerçek kodları arar, e-posta adreslerini çıkarıp `\d{6,}` kontrolü yapar. Dosyalar: account_service.py, verification_code_service.py, main.py, tests/conftest.py, test_mail_notifications.py, test_review_fixes.py. Doğrulama: `python -m pytest -q` 171 passed.
