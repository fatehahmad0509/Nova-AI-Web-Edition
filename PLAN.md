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

## Aşama 1 — Veritabanı kolonları ve migration ⬜ `[backend]`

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

## Aşama 2 — Kod altyapısı, mail göndericisi ve yapılandırma ⬜ `[backend]`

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

## Aşama 3 — Kayıt doğrulaması ve giriş kapısı ⬜ `[backend]` **(riskli)**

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

## Aşama 4 — Şifremi unuttum ve oturum düşürme ⬜ `[backend]` **(riskli)**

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

## Aşama 5 — Oturum içi şifre değiştirme ve ortak kod uç noktası ⬜ `[backend]`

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

## Aşama 6 — E-posta adresini değiştirme ⬜ `[backend]`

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

## Aşama 7 — 2FA (mail kodu) ⬜ `[backend]` **(riskli)**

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

## Aşama 8 — Bildirim mailleri ⬜ `[backend]`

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

## Aşama 9 — API istemcisi ve hata biçimi ⬜ `[frontend]`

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

## Aşama 10 — Doğrulama ekranı ve yönlendirmeler ⬜ `[frontend]`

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

## Aşama 11 — Şifremi unuttum ekranı ⬜ `[frontend]`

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

## Aşama 12 — 2FA giriş ekranı ⬜ `[frontend]`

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

## Aşama 13 — Ayarlar: şifre, e-posta, 2FA ve silme ⬜ `[frontend]`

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
