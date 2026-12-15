# История изменений WB Insight

Все записи ведутся на русском. Детальная техническая летопись с PR/SHA находится в [`docs/VERSION_HISTORY.md`](docs/VERSION_HISTORY.md), правила версионирования — в [`docs/VERSIONING.md`](docs/VERSIONING.md).

Версии до введения формальной release-policy 15 сентября 2026 года реконструированы по истории `main` и не означают существование соответствующих Git tags.

## [Unreleased]
- #265: типизированные POST/PATCH черновиков каталога проверяют владельца, текущую подписку и право тарифа `catalog_write`. Серверный флаг `CATALOG_DRAFT_WRITE_ENABLED` по умолчанию выключен; существующим тарифам право не начисляется. Публикации и обращения к площадкам отсутствуют.
- #265: внутренний сервис сохраняет черновики товаров всех четырёх видов и неизменяемые снимки. Устаревшая версия отклоняется, повтор без изменений не создаёт запись. Публикация пока не добавлена.

- #265: добавлены таблицы локальных товаров четырёх видов и торговых предложений. База запрещает связи между продавцами и дубли SKU в пределах продавца, включая архив. Интерфейс, сохранение версий и публикация не включены.

- #265: добавлена независимая идентичность кабинета для будущих PIM и логистики. Старые ключи и данные аналитики не перепривязываются; сценарий не включён в интерфейсе.

- P134: пакетное сохранение себестоимости проверяет уникальность пары «артикул WB + дата действия» до SQL; одинаковые версии в одном запросе отклоняются понятной ошибкой, разные даты для одного артикула разрешены. Добавлены регрессионные проверки.

- P133: CSV-импорт себестоимости сохраняет денежные значения через `Decimal` без промежуточного `float`, отклоняет неконечные и выходящие за диапазон суммы; пустые или ошибочные импорты возвращают HTTP 400, добавлены регрессионные тесты точности.

- P132: суммы ручных расходов проверяются на конечность, положительность после округления и вместимость в `NUMERIC(18,2)` до записи в БД; некорректные суммы приводят к HTTP 400 через существующий контракт `INVALID_EXPENSE`; добавлены параметризованные тесты.

- P131: себестоимость в сервисе не принимает NaN, бесконечности и значения вне точности `NUMERIC(15,2)`; некорректные значения отклоняются до операций БД с понятными ошибками, добавлены параметризованные тесты.

- P130: пакетное обновление себестоимости отклоняет элементы `items`, не являющиеся JSON-объектами, с HTTP 400; ошибки типов и числовых значений не превращаются в серверные ответы 500. Сервис защищён от неправильного вызова вне HTTP; добавлена регрессионная проверка.

- P129: создание и редактирование ручных расходов возвращают HTTP 400 для ошибочных полей; редактирование сначала проверяет все значения и доступность WB-кабинета, а только затем изменяет ORM-запись, исключая частичное изменение при ошибке валидации.

- P128: mutation-endpoint'ы платежей, себестоимости, ручных расходов и WB-подключений теперь принимают только корректный JSON-объект; битый JSON и другие JSON-типы возвращают явный HTTP 400 вместо 500.
- P127: в журнале и карточке платежа добавлен прямой переход в сквозную диагностику по безопасному `payment_id`; существующие deep-link для пользователя, тарифа и кабинета закреплены регрессиями.
- Security hotfix 2026-10-21: `certifi` обновлён до `2026.10.19`, а `follow-redirects` до `1.16.1`, а Vite до `7.3.7` после новых high-severity advisory; dependency audit снова должен проходить fail-closed.
- P126: добавлен read-only архив неизменяемых журналов `audit_events` и `operation_log_events` с пакетным чтением PostgreSQL, gzip JSONL, SHA-256 и проверяемым манифестом;
- архив создаётся через атомарные временные файлы с правами `0600`, каталог ограничивается `0700`, а повторная проверка не требует доступа к БД;
- P126 намеренно не добавляет purge и не ослабляет append-only триггеры: фактический срок хранения и удаление остаются заблокированы до утверждённой юридической/эксплуатационной политики;
- инструмент `ops/archive_logs.py --self-test` включён в Release integrity, документация и release-readiness синхронизированы.

- P125: в Control Panel добавлен центр операционных инцидентов поверх сквозной диагностики P122–P124; администратор видит проблемы до обращения пользователя и может сразу перейти в исходную трассировку;
- очередь объединяет ошибки и предупреждения операционного журнала с durable-состоянием платежей, подписок, WB-подключений, синхронизаций и worker lease без создания параллельного изменяемого журнала;
- платежи отдельно сигнализируют об оплате без активированной подписки, отказе, отмене и зависшем ожидании; WB — об ошибках/устаревании данных, failed-задачах, потерянной lease и сроке действия подключения;
- повторяющиеся сигналы объединяются устойчивым fingerprint, доступны фильтры по периоду, важности, подсистеме и пользователю, серверная пагинация и кнопка «Открыть в диагностике»;
- обзор Control Panel использует существующую permission-scoped сводку и показывает оператору сигнал «Требует внимания» без раскрытия секретов.

- P112: почтовая доставка переведена на единый контракт адаптеров: бизнес-логика регистрации, восстановления доступа, системных писем и кампаний больше не зависит от имени RuSender;
- каждый транспорт объявляет возможности — транзакционная отправка, кампании, RFC-заголовки, one-click unsubscribe, Reply-To, предпросмотр, идемпотентность и тип соединения; Control Panel строит выбор и диагностику по этим возможностям;
- RuSender сохранён как текущий HTTPS-адаптер на исходящем порту 443, SMTP остаётся отдельным адаптером; добавление следующего HTTPS-провайдера не требует переписывать очередь и высокоуровневые почтовые сценарии;
- ошибки транспортов приведены к общему безопасному контракту, добавлены regression-тесты против возврата vendor-specific проверок, обновлены архитектура и production-конфигурация.

- Безопасность CI: `PyJWT` обновлён с 2.14.0 до 2.15.0 после обнаружения `PYSEC-2026-4141` обязательным `pip-audit`; backend-тесты снова допускаются к запуску после прохождения dependency audit.

Параллельные улучшения после фиксации acceptance-candidate. Они не входят в тестируемую ветку `release/0.9.0-beta.1-acceptance` на SHA `71aa437198f872a4285a4ee7539b771b097acd42`.

- P110: базовый Modal.vue переведён на Vue Teleport в `body`, поэтому overlay и диалог больше не зависят от transform/overflow/contain контекста страницы и всегда работают относительно viewport;\n- overlay закреплён через `inset: 0`, `100vw` и `100dvh`; прокрутка фоновой страницы блокируется на время открытого диалога с корректным счётчиком нескольких модалок;\n- focus trap, Escape, overlay click, темы и размеры small/medium/large/xlarge сохранены;\n\n- P109: исправлено viewport-позиционирование модальных окон внутри route transition: постоянный transform containing block больше не ограничивает fixed-overlay областью страницы;
- базовый Modal.vue теперь сам определяет размеры small/medium/large/xlarge и ограничивает внутреннее переполнение;
- форма редактирования пользователя переведена на широкий двухколоночный desktop-layout с возвратом к одной колонке на узких экранах;

- P108: карточочная сетка тарифов заменена компактным responsive-списком с одной кнопкой действий на строку; системный demo визуально отделён от обычных тарифов;
- удаление тарифа оформлено как lifecycle «деактивировать → подтвердить код → удалить навсегда»; активный и системный тарифы backend удалить не позволяет;
- перед удалением backend проверяет исторические ссылки из подписок и платежей; используемый тариф остаётся неактивным и возвращает понятный 409 вместо ошибки внешнего ключа;
- frontend показывает причину блокировки удаления и количество связанных подписок/платежей, когда тариф уже использовался;

- P107: экран ролей упрощён: первым показываются только фактически назначенные роли пользователей, а техническая permission-матрица перенесена в раскрываемый справочный блок;
- удалён предвыбранный select будущей роли из таблицы; изменение выполняется отдельной модалкой «Изменить роли», где явно разделены текущие роли и добавление новой;
- назначение super_admin требует точного подтверждения email целевого пользователя и дополнительно проверяется backend-ом;
- карточка пользователя использует тот же единый редактор ролей; устаревший assign_role.vue удалён;

- P106: список пользователей Control Panel переработан для компактного desktop/mobile отображения: действия сведены к одной кнопке, тип аккаунта и роли объединены, дата регистрации больше не ломает ширину таблицы;
- фильтры применяются автоматически с debounce поиска; добавлен отдельный фильтр типа аккаунта, а поиск расширен до UUID, ИНН, отдела и должности;
- backend получил allowlist-сортировку asc/desc по имени, email, телефону, типу, статусу и дате регистрации; frontend показывает направление сортировки в заголовках;
- действие «Удалить…» теперь видно до деактивации и ведёт через понятный двухшаговый мастер: деактивация → точное подтверждение email → необратимое удаление;
- поздние ответы автофильтрации отбрасываются по поколению запроса, чтобы старый результат не перезаписывал новый фильтр;

- P105: список пользователей Control Panel получил явные действия деактивации, повторной активации и необратимого удаления с подтверждением email; destructive-действия больше не спрятаны только в карточке пользователя;
- суперадминистратор может создать служебный аккаунт с временным паролем и ролью admin/manager/support/analyst; создание super_admin остаётся отдельным защищённым role-management действием;
- клиентские аккаунты намеренно не создаются административной формой: обычная регистрация остаётся единственным контуром фиксации пользовательских юридических согласий;
- backend-контракт создания staff-аккаунта проверяет email/телефон/пароль/роль, уникальность идентификаторов и журналирует административное создание;

- P104: восстановлена совместимость с WB-токенами, сохранёнными до перехода 30 апреля 2026 года на отдельный производный ключ пользователя; расшифровка сначала использует текущую схему, затем безопасный legacy fallback;
- при успешной ручной проверке legacy-токен автоматически перешифровывается текущей схемой `master key + user_id`; повреждённый или уже нерасшифровываемый ciphertext возвращает понятную ошибку замены токена вместо `500`;
- тесты закрепляют текущий round-trip, чтение исторического Fernet ciphertext и fail-safe обработку нечитаемой записи;

- P103: устранён тупик seller analytics для staff/super_admin: состояние недоступного кабинета теперь ведёт прямо во вкладку «Кабинеты WB», которая доступна рабочему аккаунту без открытия клиентских расчётных вкладок;
- в управлении подключениями добавлена ручная повторная проверка сохранённого токена через Wildberries API; подтверждённый отозванный или истёкший токен получает фактический статус, временная недоступность WB не портит сохранённое состояние;
- исправлены русские формулировки количества проблемных подключений и добавлены понятные действия для добавления, проверки и удаления токена;

- P102: на главном дашборде появился мастер первого запуска, который ведёт нового продавца через подключение Wildberries, первичную синхронизацию и необязательное добавление себестоимости;
- отсутствие подключённого кабинета больше не выглядит как общая ошибка аналитики: пользователь получает отдельное состояние с прямым переходом к подключению;
- прогресс первичной синхронизации автоматически обновляется, а аналитика открывается после появления первых пригодных данных, не требуя ждать завершения всех источников;
- форма подключения WB получила короткую пошаговую инструкцию, перечень минимальных read-only категорий и человекочитаемую диагностику ошибок токена;
- профиль поддерживает глубокие ссылки на вкладки подключений, себестоимости и расходов; frontend-контракт закрепляет новый onboarding-flow.

- P81: все refresh-пути используют один запрос; logout и новая login-сессия инвалидируют незавершённый refresh/restore предыдущего поколения;
- поздний ответ старой сессии больше не может восстановить access JWT или очистить более новую сессию;
- публичные auth-маршруты, включая login/logout/password reset/email verification, исключены из автоматического refresh-retry после `401`;
- frontend CI закрепляет generation-guard, single-flight и stale-session контракт;
- P82: статус свежести теперь учитывает тарифный `sync_frequency_hours`; исторический success старше интервала помечается как `stale`, а не как «актуально»;
- API возвращает тарифный freshness interval/cutoff и счётчики свежих/устаревших кабинетов по каждой сущности;
- Overview и общий статус кабинета показывают интервал тарифа, по которому определяется актуальность;
- P83: тарифный CRUD приведён к единой request-транзакции — service-layer больше не проглатывает DB/flush/execute ошибки и не делает локальный rollback;
- handlers тарифов больше не выполняют ручной commit/rollback и не возвращают `str(e)`; внутренние ошибки проходят через общий безопасный 500-handler;
- duplicate code, системный demo, обязательные лимиты и некорректная цена остаются явными бизнес-валидациями 4xx с русскими сообщениями;
- удалён отладочный dump тарифных лимитов из runtime-логов, добавлены regression-контракты транзакционной границы;
- P85: административные boolean-флаги платёжных и почтовых настроек принимают только реальные JSON `true/false`; строки `"false"`, `"0"` и другие неявные значения больше не преобразуются в `True`;
- строгая проверка применяется к `enabled`, `is_default`, `clear_secrets`, `clear_credentials` и `starttls`; некорректный тип возвращает явную ошибку валидации;
- regression-тесты блокируют возврат небезопасного `bool(values...)` для входных административных JSON-флагов;
- P84: Control Panel получил отдельное необратимое удаление пользователей, доступное только ролям `admin` и `super_admin` через разрешение `users:delete`;
- permanent delete доступен только для уже деактивированного чужого аккаунта, требует точного подтверждения email и запрещает self-delete;
- обычный admin не может удалить `super_admin`; защита sensitive-target сохраняется на backend независимо от UI;
- lifecycle evidence переживает физическое удаление благодаря `ON DELETE SET NULL` и сохраняет `deleted_user_id` без email в `event_data`;
- frontend использует отдельную опасную модалку с явным предупреждением о необратимости, а regression-тесты закрепляют RBAC, подтверждение и API-контракт;
- P86: управление системными ролями получает строгую валидацию JSON, UUID и кода роли; malformed/unknown input больше не превращается в необработанный `500`;
- назначение отсутствующему пользователю возвращает `404`, повторное назначение — `409`, базовая роль `user` остаётся защищённой;
- запрещено снимать `super_admin` с собственного аккаунта и удалять последнего `super_admin`;
- перед удалением роли `super_admin` все её назначения блокируются через `SELECT ... FOR UPDATE`, чтобы параллельные запросы не могли оставить систему без суперадмина;
- OpenAPI-tag контура ролей приведён к русскому системному контракту, regression-тесты закрепляют 4xx-семантику и транзакционную блокировку;
- P87: карточка пользователя больше не предлагает снять собственную роль `super_admin`; UI использует единый guard `canRemoveRole` и повторяет backend self-demotion policy;
- кнопка удаления собственной роли скрыта, прямой вызов UI-handler также блокируется, а пользователю показывается понятное объяснение запрета;
- frontend API-contract test закрепляет совпадение UI и backend role-management guard;
- P88: управляемая конфигурация Сбер-эквайринга больше не может направить реквизиты мерчанта на произвольный узел; шлюз обязан использовать HTTPS, маршрут `/ecomm/gw/partner/api/v1` и доверенный домен Сбера;
- режим `test` допускает только тестовые узлы `ecomift.sberbank.ru` / `ecomtest.sberbank.ru`, режим `live` запрещает тестовый контур и требует домен `sberbank.ru`;
- уже сохранённая небезопасная конфигурация получает `ready=false` и не выбирается для создания платежа или проверки статуса;
- сохранение конфигурации провайдера выполняется внутри точки сохранения транзакции: отклонённая финальной проверкой готовности настройка откатывается и не может частично сохраниться после ответа `400`;
- таймаут принимает только конечное значение от 0 до 120 секунд, код валюты — ровно три цифры, а в рабочем окружении `return_url` / `fail_url` обязаны использовать HTTPS;
- Панель управления показывает допустимые шлюзы Сбера для `test/live`, а регрессионные тесты закрепляют политику URL, безопасную обработку старых настроек и транзакционную точку сохранения;
- P89: регистрация пользователя переведена на единый атомарный savepoint — пользователь, базовая роль, юридические согласия, opt-out рассылки и demo/verification-mail больше не могут частично сохраниться;
- duplicate/unique conflict откатывает только savepoint и возвращает прежний `409`, а внутренние ошибки продолжают проходить через общий request rollback;
- P99: регистрация преобразует в `409 REGISTRATION_CONFLICT` только известные уникальные ограничения email/телефона/ИНН; посторонние `IntegrityError` больше не маскируются под конфликт пользовательских идентификаторов и проходят в общий безопасный 500-контур;
- классификатор учитывает текущие имена уникальных индексов и драйверные `constraint_name` / `diag.constraint_name`; regression-тесты закрепляют rollback только nested savepoint без ручного rollback request-сессии;
- P100: удалена публичная legacy-заглушка `GET /users/`, которая без авторизации возвращала пустой объект и не имела продуктового назначения;
- управление пользователями остаётся только в защищённом `/control-panel/users`, а regression-тест закрепляет отсутствие `/users` и `/users/` в OpenAPI;
- P101: два параллельных контура самостоятельной смены email объединены в один: страница безопасности аккаунта и профиль используют `/dashboard/profile/email-change/request` и `/dashboard/profile/email-change/cancel`;
- старые `/account/email/change-request` удалены из backend, поэтому блокировка пользователя, ограничение повторной отправки, отзыв токенов подтверждения и журналирование больше не расходятся между двумя реализациями;
- backend-тест закрепляет отсутствие старого маршрута и наличие канонического, frontend-проверка контракта запрещает возвращать старый адрес API; затронутые комментарии и названия групп OpenAPI приведены к русскому системному контракту;
- из auth handler удалены ручные `db_session.rollback()`; regression-тесты закрепляют savepoint rollback для duplicate, ошибки базовой роли и отсутствующего demo-тарифа;
- P90: availability preflight регистрации строго валидирует JSON/email/телефон/ИНН и возвращает `400` вместо необработанного `500` на malformed input;
- телефон нормализуется в тот же формат `+7XXXXXXXXXX`, который хранится после регистрации, поэтому занятый номер больше не может ошибочно считаться свободным;
- frontend availability-check для email/телефона/ИНН работает fail-closed при сетевой ошибке, а номер телефона больше не выводится в browser console;
- frontend contract test закрепляет fail-closed UX и отсутствие PII debug-log;
- P91: email пользователя становится единым case-insensitive идентификатором — новые регистрации сохраняют lowercase, а поиск/login/reset находят аккаунт независимо от регистра ввода;
- SQLAlchemy metadata и PostgreSQL получают уникальный индекс по `lower(email)`, исключающий создание двух аккаунтов, различающихся только регистром;
- миграция fail-closed проверяет существующие case-дубликаты и требует разрешить их вручную вместо автоматического слияния или удаления аккаунтов;
- исторический регистр существующих email не переписывается: изменение ограничено уникальностью и канонизацией новых записей;
- P92: из регистрации юридического лица удалены поля расчётного счёта и БИК, которые backend-модель не сохраняла и система нигде не использовала;
- registration payload больше не содержит несохраняемые банковские реквизиты, поэтому пользователь не вводит данные, которые затем молча теряются;
- frontend contract test блокирует возврат этих полей без реального backend-контракта хранения;
- P93: `/auth/registration` строго валидирует JSON-структуру и поля на backend, а malformed payload больше не доходит до транзакции;
- email/телефон канонизируются до savepoint, тип пользователя/ФИО/пароль/ИНН/КПП/юр. адрес/timezone/newsletter-флаг проверяются до записи в БД;
- неподдерживаемые поля direct API отклоняются, поэтому старые `bank_account`/`bik` больше нельзя молча отправить и потерять;
- oversized значения и пароль вне bcrypt UTF-8 лимита получают предсказуемый `400`;
- затронутые auth/password validation messages приведены к русскому системному контракту; login email теперь нормализуется через trim/lowercase до проверки формата, regression-тесты отделяют input-validation от атомарности регистрации;
- P94: ИНН пользователя получает DB-уникальность на уровне непустого `trim(inn)`, чтобы параллельные регистрации и admin-edit не могли обойти preflight-проверку;
- lookup и insert нормализуют внешние пробелы ИНН, а миграция fail-closed останавливается при исторических дублях после `trim`;
- partial functional index не ограничивает пользователей без ИНН и не переписывает исторические значения автоматически;
- P95: admin edit пользователя использует тот же canonical identity-контракт, что регистрация: email lowercase/format, телефон `+7XXXXXXXXXX`, ИНН/КПП/юр. адрес и entity-specific правила;
- изменение ИНН проверяет текущего владельца до записи, а конкурентный unique-conflict внутри savepoint возвращает стабильный `409 USER_IDENTITY_CONFLICT` вместо случайного `500`;
- `is_staff` принимает только реальный JSON boolean, malformed admin payload получает `400`;
- общие email/phone/INN normalizer вынесены в `services/user_identity.py`, чтобы registration и Control Panel не расходились повторно;
- P96: тип продавца в self-service профиле стал read-only, потому что изменение legal identity требует согласованной проверки ИНН/КПП/юридического адреса;
- backend отклоняет попытку сменить `entity_type` через профиль с `409 ENTITY_TYPE_CHANGE_REQUIRES_ADMIN`, но принимает прежнее значение для совместимости со старыми клиентами;
- malformed и неподдерживаемые поля self-service профиля получают стабильный `400`; frontend больше не отправляет и не редактирует `entity_type`;
- frontend contract test закрепляет read-only отображение типа продавца и пояснение административной проверки;
- P97: завершён self-service flow подтверждаемой смены email через существующие `pending_email`, durable outbox и одноразовые verification-токены;
- новый адрес остаётся `pending_email` до подтверждения, текущий email продолжает использоваться для входа, а после подтверждения существующий verification-flow ротирует `session_version` и отзывает неиспользованные reset-токены;
- запрос смены email валидирует JSON и адрес, блокирует уже занятый email, fail-closed проверяет готовность verification-mail и не помещает адрес в открытом виде в idempotency key/lifecycle evidence;
- смена pending-адреса сериализуется блокировкой строки пользователя, сразу отзывает старые неиспользованные verification-токены и использует реальный resend-throttle по durable outbox;
- профиль показывает ожидающий подтверждения адрес, позволяет повторно отправить письмо и отдельно отменить pending-смену; отмена также отзывает verification-токены;
- телефон честно помечен как изменяемый только администратором до появления отдельного подтверждаемого phone-flow;
- frontend contract test блокирует возврат ложной подсказки о self-service подтверждении телефона и потерю cancel-flow;
- P98: подтверждение email переведено на nested savepoint — конкурентный конфликт адреса остаётся стабильным `409 EMAIL_ALREADY_EXISTS`, но handler больше не делает ручной rollback request-сессии;
- confirm/resend строго принимают JSON-объект с разрешёнными полями, malformed/unsupported payload и невалидные token/email получают предсказуемый `400` до транзакционного действия;
- resend использует общий email-normalizer и безопасный интервал `max(1, ...)`, поэтому ошибочная нулевая настройка не вызывает деление на ноль;
- OpenAPI-tag email verification и затронутые комментарии приведены к русскому системному контракту, regression-тест блокирует возврат ручного rollback.

## [0.9.0-beta.1] — candidate, обновлено 2026-09-22

Подготовлен exact beta candidate для P40 production-like acceptance. Эта запись фиксирует candidate metadata; публикация `v0.9.0-beta.1` остаётся заблокированной до полного green P40 evidence.

- завершён code-side P40 hardening: production nginx `/api` routing, strict release-smoke provenance и cleanup authenticated sessions;
- live-WB/data provenance связывает credential validation/cleanup с тем же seller account и защищённым data-accuracy input;
- добавлен условный Sber sandbox merchant proof без сохранения merchant secrets/order/form URL в evidence;
- role-aware staff workspace отделяет рабочие приоритеты super_admin/admin/manager/support/analyst от seller dashboard; обычный клиент не получает Control Panel;
- расширено администрирование пользователей: профиль/контакты/staff-атрибуты, ручная email-верификация, activation/deactivation и revoke sessions с lifecycle/audit evidence;
- transactional mail получил нативный RuSender HTTPS provider: encrypted bearer token, provider idempotency/retry classification, Control Panel selector и тест отправки без зависимости от SMTP-портов хостинга;
- password recovery доведён до production flow: anti-enumeration, resend throttle, durable idempotency, digest-only one-time token, browser URL cleanup и session-version rotation;
- Control Panel приведён к единому responsive UI pattern для overview/users/user-detail/roles/tariffs/payments/mail/audit, включая light/dark/reduced-motion и доступные segmented/filter controls;
- UX acceptance расширен на role-aware staff states, lifecycle user-detail states и RuSender gateway; Release integrity теперь self-test-ит этот контракт;
- добавлен provider-neutral IMAP helper для real-mail acceptance: credentials только через environment, mailbox read-only, наружу выдаётся только URL с `#token=`;
- mail bootstrap для `MAIL_CONFIG_SOURCE=auto` переведён на DB-first runtime semantics: placeholder ENV fallback больше не блокирует запуск, если реальный encrypted provider настроен из Control Panel; verification/recovery readiness отображаются отдельно;
- backend release warnings дочищены: современный SQLAlchemy declarative import, реальный PostgreSQL application_name, уникальные OpenAPI operation IDs для Sber callback и корректный CI JWT secret;
- release smoke получил authenticated mail-gateway preflight: проверяет effective provider, transport readiness и отдельно readiness email verification/password recovery до real-mail lifecycle;
- staff account profile отделён от seller-настроек: сотрудники больше не видят тариф/WB-подключения/себестоимость/расходы в своём основном профиле, seller-функции остаются во вторичном analytics workspace;
- staff workspace получил permission-scoped operational attention: клиентские account health, mail/payment сигналы и system health показываются только ролям с соответствующими backend permissions;
- клиентские health-метрики отделены от внутренних staff-аккаунтов, а Control Panel user list переведён на server-side search/filter/pagination вместо безлимитной выгрузки всей базы;
- lifecycle admin hardening закрывает деактивацию super_admin обычным admin и случайную self-deactivation оператора через Control Panel;
- RuSender diagnostics сохраняют/показывают только bounded machine-readable provider code без raw response body;
- P40 mail preflight реально выполняется до disposable registration, а strict evidence требует `mail_gateway_ready` и связывает expected/observed provider именно с RuSender;
- password-reset acceptance теперь фактически доказывает resend throttle/idempotent queue materialization двумя немедленными запросами и проверяет `session_revoked` для ранее выданного access JWT;
- добавлен fail-closed `--beta-gate`: перед первым HTTP-запросом он требует HTTPS, beta VERSION, structured evidence, RuSender verification/recovery, audit, real WB token и полный disposable mail flow;
- dev-first release flow закреплён: рабочие ветки идут в `dev`, а `main` принимает только release/release-candidate promotion;
- self-hosted CI переведён на consolidated validation и защищён от повторного накопления PostgreSQL anonymous volumes/CI images;
- подключение нового кабинета Wildberries больше не ждёт 10-минутного фонового поиска: состояния и первичные задачи синхронизации создаются сразу в транзакции подключения; ошибки сохранения кабинета больше не скрываются, а устаревший `backend/services/sync.py` удалён;
- фоновые WB-задачи получили однозначные названия по назначению: поиск недостающих состояний, постановка просроченных задач и обработчик очереди;
- обзор продавца показывает безопасную сводку свежести по всем 10 сущностям синхронизации; для нескольких кабинетов готовность не считается полной, пока не обновлены все выбранные кабинеты;
- первичная синхронизация нового кабинета больше не возвращает ложный `NOT_SYNCED`, пока фоновые задачи уже выполняются; старый маршрут подключения Wildberries использует тот же bootstrap, что и основной;
- повторная фоновая синхронизация больше не скрывает уже сохранённые KPI и графики: пользователь продолжает видеть последние успешные данные с явной пометкой об обновлении;
- общий селектор кабинета показывает состояние свежести на всех аналитических разделах и обновляет его без тяжёлого пересчёта дашборда через отдельный маршрут только для чтения;
- недоступные подключения Wildberries больше не сводятся к общему статусу «Недоступен»: интерфейс различает отозванный, истёкший, отключённый и действующий, но находящийся вне лимита тарифа кабинет;
- после добавления или удаления кабинета общий список аналитики обновляется сразу без перезагрузки страницы; повторное уведомление об успешном подключении удалено;
- кэш кабинетов изолирован между пользовательскими сессиями: выход очищает списки и выбранный кабинет, а поздние ответы запросов предыдущей сессии отбрасываются по поколению состояния;
- проверка контрактов клиентского приложения закрепляет очистку кэша при выходе и смене пользователя;
- ошибка БД при удалении подключения Wildberries больше не проглатывается сервисом: request-транзакция получает исключение и выполняет штатный rollback вместо попытки commit аварийной сессии;
- необработанные серверные ошибки получают единый безопасный ответ `500` с русским сообщением без внутренних деталей исключения;
- системные сообщения, комментарии и описания в ядре БД, авторизации, доступа к кабинетам и семантических метрик переведены на русский язык; регрессионный тест блокирует возврат известных англоязычных фраз;
- общая граница маркетплейсов, почтовые адаптеры RuSender/SMTP и клиент эквайринга Сбера приведены к русскому системному контракту; человекочитаемые исключения интеграций теперь формулируются по-русски, машинные коды провайдеров сохранены неизменными;
- весь runtime-слой интеграции Wildberries — HTTP client, rate limiter, token metadata/live validation, endpoints и normalizer’ы — приведён к русскому системному контракту без изменения endpoint names, JWT claims и машинных error codes;
- модель и PostgreSQL-комментарии таблицы `api_tokens` переведены на русский язык отдельной Alembic-миграцией от актуальной head `e2b7c4d9a611`; downgrade снимает новые комментарии, не возвращая английский текст;
- шесть обязательных release workflow теперь запускаются на каждом `push` в `dev/main` независимо от изменённых путей; PR-проверки остаются path-scoped, а отдельный self-test защищает exact-head CI contract от регрессии;
- frontend package metadata и lockfile синхронизированы с каноническим `VERSION`.

До фактического release обязательны consolidated exact-head CI, production-like deploy/rollback, real RuSender verification/recovery lifecycle, WB seller/data-accuracy, staff/client UX, secrets и backup/restore evidence, затем complete beta manifest.

## [0.9.0-alpha.11] — 2026-09-16

P34 — закрытие разрыва между beta readiness и release-evidence contract. PR #53, merge `2b0ce4522adda642f6af8fa78b30e5440a7469be`.

- beta manifest больше не может считаться полным только по `ci + core_smoke + data_accuracy`;
- обязательный beta evidence set синхронизирован с дорожной картой: `ci`, `deployment`, `core_smoke`, `account_lifecycle`, `ux_smoke`, `secrets_review`, `data_accuracy`;
- RC наследует весь beta-набор и добавляет `wb_full_sync`, `sber_payment`, `operations`, `backup_restore`, `legal`; stable наследует RC и добавляет `rc_signoff`;
- release stage теперь связан с канонической версией: beta требует `*-beta.N`, RC — `*-rc.N`, stable — версию без prerelease suffix;
- `--commit` обязан быть полным 40-символьным Git SHA, environment — непустым;
- неизвестные и пустые evidence artifacts отклоняются;
- `data_accuracy` проверяется как machine-readable schema v1 со `status=pass`, ненулевыми periods/metrics и SHA-256 входа/policy;
- manifest schema поднята до v2;
- Release integrity содержит positive/negative contract tests для полного beta-набора, старого неполного набора, неверного SHA, alpha-version, пустого artifact и failing data-accuracy evidence;
- `RELEASE_EVIDENCE.md`, roadmap, readiness и versioning синхронизированы с фактическим contract.

Финальный exact head P34 `0d0d3d6c7c9f17f569f816bd79d9577b7fc226e6` прошёл Backend security, Frontend build, Database migrations и Release integrity.

Дополнительный hardening той же `alpha.11` baseline:

**P36 — systemd deployment hotfix. PR #55, merge `d4c8a20d6ecc75ab9cd8449bd55f6b2ce4242d9c`.**

- добавлен `ops/update_systemd.sh` для безопасного обновления Ubuntu/systemd deployment;
- updater fail-closed проверяет Python 3.12 и Node `^20.19` или `>=22.12` до изменения окружения;
- полный update требует clean Git tree и fast-forward-only `main`;
- backend разворачивается в fresh Python 3.12 venv, затем выполняются requirements, Alembic, frontend `npm ci`/build, controlled venv swap, restart backend/Celery/Beat и readiness check;
- предыдущий venv сохраняется для диагностики;
- добавлены `--preflight-only`, CI workflow `systemd-updater` и `docs/SYSTEMD_DEPLOYMENT.md`.

**P35 — обязательное data-accuracy coverage. PR #56, merge `d2e782208228fbe60cb92b9e61fbf8d325f0e839`.**

- каждая policy-required метрика теперь обязана присутствовать в каждом acceptance-периоде;
- пропущенная обязательная метрика становится `missing` и блокирует acceptance;
- input не может понизить обязательность через `required:false`;
- любое изменение tolerance/mode относительно policy требует `override_reason`;
- отчёт фиксирует required metric/observation counts и причины overrides;
- Release integrity проверяет passing, failing, incomplete, required-downgrade и tolerance-override scenarios;
- exact P35 head `7e88182533f7d3a8baf813bcaeeb19d7442db0d3` прошёл Release integrity полностью зелёным.

P35 и P36 не добавляют новую runtime capability и поэтому не создают отдельный product version: они усиливают существующий `0.9.0-alpha.11` pre-beta baseline. Beta всё ещё требует фактических production-like deployment/rollback, SMTP/lifecycle, UX/secrets review и real-seller data-accuracy evidence.

## [0.9.0-alpha.10] — 2026-09-16

P33 — fail-closed production configuration перед beta. PR #51, merge `9dacaee426937c7466ac22cedd878e11b53cc472`.

- добавлен единый production preflight, который запускается при импорте `settings` и поэтому одинаково защищает API, Celery worker/beat и Alembic;
- production больше не стартует с `DEBUG=true`, HTTP base URL/origin, зарезервированными `example.com/.org/.net` hostnames или `replace-with-*` endpoints;
- запрещены известные слабые/шаблонные DB/JWT/WB/Sber secrets; для production DB password требуется минимум 16 символов, для JWT secret — минимум 32;
- `API_TOKEN_ENCRYPTION_KEY` валидируется как реальный Fernet key до запуска приложения;
- `LEGAL_EVIDENCE_HMAC_KEY` стал отдельным обязательным production secret длиной минимум 32 символа; шаблонный ключ больше не может незаметно использоваться для consent evidence;
- при включённом Sber acquiring production требует реальные HTTPS gateway/return/fail URLs и неплейсхолдерные merchant credentials;
- при включённом password recovery production отклоняет example/reset URL, example SMTP host/sender, отключённый STARTTLS и шаблонные SMTP credentials;
- `.env.production.example` теперь явно помечен как намеренно неготовый к запуску до замены placeholders;
- Release integrity проверяет отрицательный contract: неизменённый production template обязан fail-closed, а CI-only безопасный набор должен успешно импортировать полный FastAPI app;
- добавлены regression tests на core production preflight, Sber и lifecycle/SMTP validation.

P33 прошёл exact-head green CI по Backend security, Frontend build, Database migrations и Release integrity. Он не означает прохождение beta-gates: production-like HTTPS deployment, реальный SMTP delivery smoke, WB seller data-accuracy acceptance и полный beta evidence manifest должны быть подтверждены фактически.

## [0.9.0-alpha.9] — 2026-09-16

P32 — надёжная регистрация и автоматизированный disposable beta-smoke. PR #49, merge `7206df554e6f98c2533160385d9ad7d27c704268`.

- исправлен реальный demo-onboarding bug: `TariffPlan.code` канонически использует lowercase `demo`, а `create_demo_subscription()` больше не ищет несовместимый `DEMO`;
- `insert_user()` больше не проглатывает ошибку `flush()`: DB failure передаётся владельцу request-транзакции и не оставляет `AsyncSession` в скрытом failed-state;
- registration handler явно откатывает `IntegrityError` и возвращает стабильный `409 REGISTRATION_CONFLICT` без утечки деталей БД;
- ошибка создания базовой роли `user` теперь откатывает регистрацию целиком, вместо частично созданного аккаунта;
- регистрация пользователя, роль, immutable legal consent evidence и demo subscription остаются единым транзакционным сценарием;
- добавлен authenticated read-only `GET /legal/consents/me`, возвращающий только пользовательскую consent-аудит информацию без `ip_hmac`/`user_agent_hmac`;
- `ops/release_smoke.py` по умолчанию создаёт disposable user, принимает актуальные registration documents, проверяет активную demo subscription и точные сохранённые document version/SHA-256;
- disposable smoke дополнительно доказывает cookie-only refresh restore, soft-deactivation, отсутствие refresh после деактивации и запрет повторного login для inactive account;
- disposable account использует отдельный HTTP client и автоматически деактивируется после проверки; credentials/session values не печатаются;
- добавлены regression tests на propagation DB failure, rollback duplicate/role failure, lowercase demo lookup и privacy-safe consent API;
- `--skip-disposable-registration`/`SMOKE_SKIP_DISPOSABLE_REGISTRATION` оставлены только как явный escape hatch для специализированных прогонов.

P32 усиливает code-side beta acceptance baseline, но **не означает прохождение beta-gates**: production-like HTTPS deployment, реальный SMTP recovery smoke, WB seller data-accuracy acceptance и полный beta evidence manifest по-прежнему должны быть выполнены фактически.

## [0.9.0-alpha.8] — 2026-09-15

P31 — безопасный жизненный цикл аккаунта и support-процедуры перед beta. PR #47, merge `6cb34aa9b4633e20d1810b6a5edd690056cde986`.

- добавлен password recovery через одноразовую ссылку и подтверждённый email-канал;
- reset token генерируется криптографически случайным, а в PostgreSQL хранится только SHA-256 digest; старые и использованные ссылки инвалидируются;
- raw reset token передаётся во frontend через URL fragment `#token=...`, поэтому nginx/HTTP access logs не получают секрет в request URI;
- публичный reset request не раскрывает существование аккаунта, а недоставленный email откатывает созданный token;
- production password recovery fail-closed требует HTTPS reset URL и `SMTP_STARTTLS=true`; SMTP TLS использует системную проверку сертификата;
- login/access/refresh JWT привязаны к durable `session_version`; смена пароля, отзыв сессий, деактивация и повторная активация делают старые токены недействительными;
- refresh-cookie по-прежнему управляется единым `core.session_cookie`, legacy cookie rewriting удалён;
- пользователь может отключить продление только платной `ACTIVE`-подписки; доступ сохраняется до конца оплаченного периода, demo не маскируется под платное автопродление;
- пользователь получил отдельный экран безопасности с recovery и подтверждаемой soft-deactivation;
- soft-deactivation немедленно закрывает доступ, отзывает marketplace credentials, инвалидирует reset-ссылки и ставит остановку продления, но не выполняет необратимый hard purge;
- технический retention после деактивации конфигурируется отдельно; окончательный срок остаётся зависимым от утверждённой legal/retention policy;
- late Sber callback и account deactivation сериализованы через блокировку строки пользователя: платёж сохраняет правдивый `SUCCEEDED`, но деактивированный аккаунт не получает новую подписку из race-condition;
- control-panel получил явную admin-защиту lifecycle routes, отзыв сессий, reactivation и просмотр append-only lifecycle events;
- обычный `admin` не может выполнять security-sensitive reactivation/revoke-sessions над `super_admin`; такие действия требуют `super_admin`;
- support может фиксировать только разрешённые access/payment/refund review events с actor/reference без прямого редактирования production DB;
- `/account/*` добавлен в production same-origin nginx gateway и закреплён container smoke-проверкой;
- password reset по умолчанию отключён до фактической настройки и smoke SMTP-провайдера;
- добавлены regression tests lifecycle/session/payment/RBAC/transport invariants и Alembic migration `c8e5f1a2b934`;
- Alembic model registry и migration comments синхронизированы с ORM, чтобы `alembic check` не допускал schema drift.

P31 закрывает code-side baseline account lifecycle, но не объявляет beta: до `0.9.0-beta.1` всё ещё нужны реальный production-like HTTPS deployment, SMTP smoke, core release smoke, WB seller data-accuracy acceptance и полный beta evidence manifest.

## [0.9.0-alpha.7] — 2026-09-15

P30 — beta-readiness acceptance tooling и release evidence. PR #46, merge `77f1ec19cbe565cdbaca2a65a2c4cd7d5199ff5f`.

- добавлена versioned policy сверки ключевых WB Web v1 метрик;
- денежные значения сравниваются через `Decimal`, без ошибок float-округления;
- поддерживаются absolute/relative/either/both tolerance modes;
- обязательное отсутствующее значение и превышение tolerance блокируют acceptance;
- `ops/data_accuracy_acceptance.py` формирует машинный JSON и Markdown-отчёт с SHA-256 входа и policy;
- добавлены положительный и отрицательный CI fixtures, чтобы runner не мог «всегда проходить»;
- `ops/release_evidence.py` связывает stage, exact commit, version, environment и SHA-256 evidence artifacts;
- определены обязательные evidence kinds отдельно для beta, RC и stable;
- Release integrity получил отдельный `acceptance-tools` job с positive/negative contract tests;
- изменение корневого `VERSION` теперь автоматически запускает Backend security и Database migrations, поэтому release-candidate head всегда проходит полный backend/migration gate;
- добавлены `docs/DATA_ACCURACY_ACCEPTANCE.md` и `docs/RELEASE_EVIDENCE.md`;
- P30 намеренно не назначает beta: `0.9.0-beta.1` разрешена только после фактического production-like smoke и реальной data-accuracy сверки.

## [0.9.0-alpha.6] — 2026-09-15

P29 — dependency/security hardening и полная ревизия документации. PR #44, merge `6a4e754738617085a22e540a84b5c8ee5e0854d1`.

- frontend dependency tree обновлён после фактического security audit;
- Axios переведён на исправленную release line `^1.18.0`;
- удалён ошибочно включённый в browser dependencies пакет `node`;
- безопасные transitive versions закреплены для `follow-redirects`, `form-data`, `nanoid` и `postcss`;
- CI проверяет production и полный frontend dependency tree через `npm audit`;
- backend CI дополнен `pip-audit` production requirements;
- первый backend audit выявил проблемы в `cryptography`, `ecdsa`, `pyasn1`, `python-dotenv`, `starlette`;
- цепочка `python-jose -> ecdsa` удалена, HS256 JWT переведён на PyJWT;
- FastAPI/Starlette, cryptography и python-dotenv обновлены до исправленных веток;
- итоговый backend audit: `No known vulnerabilities found`;
- route tests переведены с внутренних структур FastAPI на публичный OpenAPI contract;
- nginx container smoke получил bounded backend-readiness retry;
- временный self-write lockfile flow отключён, постоянный frontend CI read-only;
- документация перестроена в единый `docs/`-портал;
- root README/SETUP и история версий приведены к фактическому состоянию;
- до beta закреплён обязательный data-accuracy gate.

## [0.9.0-alpha.5] — 2026-09-15

P28 — browser-session hardening и release smoke. PR #43, merge `351cbcd7129c69959e138918b1d621a6475af210`.

- access JWT перенесён из persistent browser storage в память приложения;
- session после reload восстанавливается через HttpOnly refresh-cookie;
- refresh возвращает новый access token и безопасный user snapshot;
- concurrent 401 используют единый refresh flow;
- frontend CI запрещает persistent access-token storage;
- production API fallback переведён на same-origin;
- nginx gateway дополнен `/billing` и `/legal`;
- release-integrity проверяет маршрутизацию на реально запущенном frontend container;
- добавлены backend session-restore regression tests;
- добавлены `ops/release_smoke.py` и `docs/RELEASE_SMOKE.md`.

## [0.9.0-alpha.4] — 2026-09-15

P27 — versioned legal documents и consent evidence. PR #42, merge `591b3919eb80403a7e4225382d996dca63b8c039`.

- backend registry legal documents с `code`, `version`, SHA-256;
- публичные legal requirements/documents API и страницы;
- immutable `legal_consents`;
- backend enforcement регистрации, billing и marketplace connection;
- privacy-minimized technical evidence;
- закрыт legacy credential-add bypass;
- тексты намеренно остаются draft до внешнего legal approval.

## [0.9.0-alpha.3] — 2026-09-15

P26 — operations hardening. PR #41, merge `76ee8651298fff99b8bf6a11921dcbfbf0916c46`.

- operational health, stale/failed sync и lease checks;
- credential/service-secret expiry monitoring;
- HTTP/5xx telemetry и deduplicated alerts;
- encrypted PostgreSQL backup/restore и isolated drill;
- реальный backup/restore CI roundtrip;
- исправлен production refresh-cookie contract и удалён legacy GET refresh.

## [0.9.0-alpha.2] — 2026-09-15

P25 — version governance и production deployment. PR #40, merge `8cad1f098ae63c813ed36aad2c462d196484153a`.

- root `VERSION` стал source of truth;
- формализованы SemVer и `alpha -> beta -> rc -> stable` gates;
- production Docker images и Compose topology;
- same-origin nginx gateway;
- deployment/upgrade/rollback runbook;
- release-integrity CI.

## [0.9.0-alpha.1] — 2026-09-15

P19–P24, PR #34–#39 — release-hardening baseline.

- WB credential compliance и JWT metadata validation;
- marketplace adapter foundation;
- credential identity/encryption foundation;
- WB production permissions/read-only/service policy и live validation;
- health/release-readiness baseline;
- Sber acquiring с idempotency и server-side confirmation.

## [0.8.0-alpha.1] — 2026-09-15

P14–P18, PR #29–#33 — feature-complete WB analytics alpha.

- единый Dashboard UX без demo KPI;
- seller settings;
- Inventory Risk/Replenishment;
- Price Monitoring;
- Finance/Reconciliation.

## [0.7.0-alpha.1] — 2026-09-15

P8–P13, PR #23–#28 — semantic/business layer.

- unified metrics semantics;
- multi-account scope;
- корректная Unit Economy;
- monthly revenue plans;
- Paid Storage;
- historical COGS и seller expenses.

## [0.6.0-alpha.1] — 2026-09-14

P5–P7, PR #20–#22 — operational/marketing fact layer.

- orders;
- sales/returns;
- advertising;
- product funnel;
- durable source cursors/rolling refresh.

## [0.5.0-alpha.1] — 2026-09-14

P0–P4, PR #15–#19 — production-safety и durable sync foundation.

- auth/RBAC/security baseline;
- account-scoped sync;
- WB transport hardening;
- актуальные API contracts;
- durable jobs с lease/checkpoint/recovery;
- migration/test CI baseline.

## [0.4.0-alpha.1] — 2026-05-07

PR #14 — консолидация БД/требований и подготовка к production-аудиту.

## [0.3.0-alpha.1] — 2026-05-06

PR #8–#12 — ранняя WB-синхронизация и рекламный контур. PR #13 закрыт без merge.

## [0.2.0-alpha.1] — 2026-05-05

PR #4–#7 — первые полезные расчёты и Unit Economy.

## [0.1.0-alpha.1] — 2026-03-30

PR #1 — первый воспроизводимый backend/frontend baseline. PR #2/#3 закрыты без merge.

---

## Следующие release stages

- `0.9.0-beta.1` — feature freeze + реальный production-like deployment/core smoke + SMTP recovery smoke + UX/secrets review + data-accuracy acceptance;
- `1.0.0-rc.1` — real WB/Sber/prod/legal/ops gates;
- `1.0.0` — публичный stable WB Insight Web v1 из проверенного RC.

Полный план: [`docs/RELEASE_ROADMAP.md`](docs/RELEASE_ROADMAP.md).
