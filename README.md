# Codex Patcher

Туннель для Codex CLI и Codex desktop, чтобы они работали из России без VPN.

Трафик не расшифровывается: локальный роутер на `127.0.0.1:443` читает имя хоста
из TLS ClientHello и передаёт байты в ваш канал наружу. Сертификат предъявляет
сам OpenAI, поэтому в систему не ставится ни один корневой сертификат.

Работает с аккаунтом ChatGPT и с API-ключом. Для CLI и десктопа настройка одна
и та же.

## Быстрый старт для Windows

Скачай `Codex Patcher.exe` из [Releases](../../releases/latest) и запусти.
В окне нажми **ВКЛЮЧИТЬ ПАТЧЕР** — при первом запуске Windows спросит права
администратора, это нужно для `hosts` и автозапуска. Кнопка **ВЫКЛЮЧИТЬ ПАТЧЕР**
возвращает систему в исходное состояние.

Исходники окна и сборка лежат в папке [`Patcher Codex`](Patcher%20Codex).

## Что умеет

- Правит `hosts` и поднимает роутер — Codex не нужно ничего знать про прокси.
- Выходы: `ssh`, `socks5`, `http(s)`, Cloudflare Worker (`wss`), `xray`/VLESS, `direct`.
- Берёт серверы из подписки (Happ, Tesla, любой vless-список), проверяет их и
  выбирает рабочий. Российские узлы отсеиваются: OpenAI их блокирует.
- Сам находит `xray.exe` у Happ, NekoBox, v2rayN, Hiddify или скачивает
  официальную сборку Xray-core, если ничего не установлено.
- Автозапуск при входе в систему, логи, диагностика `doctor`.
- Удаление одной командой, `hosts` и `config.toml` возвращаются как были.
- Только стандартная библиотека Python, никаких зависимостей.

## Как это работает

```
codex / desktop
      │  обычный TLS 1.3, настоящий сертификат OpenAI
      ▼
hosts: api.openai.com, chatgpt.com, auth.openai.com -> 127.0.0.1
      ▼
SNI-роутер на 127.0.0.1:443
      │  имя хоста из ClientHello, дальше байты насквозь
      ▼
ваш канал наружу
      ▼
api.openai.com:443, chatgpt.com:443, auth.openai.com:443
```

MITM нет: TLS-сессия заканчивается на серверах OpenAI. Роутер видит только имя
хоста в первом пакете и больше ничего не трогает.

Порт 443 на loopback выбран потому, что Codex ходит на 443, а `hosts` не умеет
менять порт. Поэтому этот порт должен быть свободен.

## Требования

- Windows 10/11
- Python 3.9+ (`python --version`)
- Свободный порт **443 на 127.0.0.1**
- Канал наружу, который дотягивается до OpenAI

OpenAI блокирует российские адреса: `403 unsupported_country_region_territory`
на `api.openai.com` и `451` на `chatgpt.com/backend-api`. Туннель это не обходит,
он только направляет трафик в ваш канал. Поэтому **выход должен быть не в РФ**,
иначе Codex будет висеть на спиннере.

## Быстрый старт

Распакуй архив, например в `C:\codex-patcher`:

```powershell
cd C:\codex-patcher
```

### Есть подписка (Happ, Tesla, vless)

```powershell
.\install.bat --official --upstream xray:auto
```

Установка найдёт ссылку на подписку в логах Happ, выберет зарубежный сервер и
проверит выход. `xray.exe` заранее ставить не нужно: патчер возьмёт его у
установленного клиента (Happ, NekoBox, v2rayN, Hiddify) или скачает официальную
сборку Xray-core. Дальше сервер меняется так:

```powershell
python codex_ru_patcher.py node --list        # список и страны
python codex_ru_patcher.py node --auto        # проверить и выбрать
python codex_ru_patcher.py node "Швейцария 2"
```

Своя подписка:

```powershell
python codex_ru_patcher.py node --url "https://.../api/subscription/vless/..." --auto
```

### Свой VPS

На сервере нужен только `sshd` и вход по ключу (`ssh root@IP` без пароля).

```powershell
.\install.bat --official --upstream ssh://root@203.0.113.10
.\install.bat --official --upstream ssh://root@203.0.113.10:2222
```

Под капотом `ssh -N -D` и локальный SOCKS5 через него.

### Готовый прокси

```powershell
.\install.bat --official --upstream socks5://user:pass@proxy.example:1080
.\install.bat --official --upstream http://user:pass@proxy.example:8080
.\install.bat --official --upstream https://user:pass@proxy.example:443
```

### Cloudflare Worker

`cloudflare/worker.js` — TCP через WebSocket, работает на бесплатном плане.

```bash
cd cloudflare
npx wrangler login
npx wrangler deploy
npx wrangler secret put TOKEN
```

```powershell
.\install.bat --official --upstream "wss://codex-patcher.<субдомен>.workers.dev/tunnel?token=<TOKEN>"
```

Если `workers.dev` режется провайдером, привяжи к воркеру свой домен.

### Уже есть VPN, и он пускает OpenAI

```powershell
.\install.bat --official --upstream direct
```

## Установка

`install.bat` запросит права администратора — они нужны один раз, для `hosts`.

Что происходит:

1. В `hosts` появляется блок `codex-ru` с маркерами.
2. Туннель стартует в фоне, без консольного окна.
3. Создаётся задача `CodexRuRelay` — автозапуск при входе.
4. Идёт проверка: настоящий TLS до `api.openai.com` через туннель.

`--official` возвращает `~/.codex/config.toml` на официальные эндпоинты. Нужен,
если там прописан сторонний шлюз: с ним Codex ходит мимо OpenAI, и туннель не
участвует. Старый конфиг остаётся в `~/.codex/config.toml.codex-ru.bak`.

## Вход в Codex

Аккаунт ChatGPT:

```powershell
codex login
```

Браузер откроет `auth.openai.com` — он тоже идёт через туннель, так что логин
проходит без VPN. Токены лягут в `~/.codex/auth.json`.

API-ключ:

```powershell
setx OPENAI_API_KEY "sk-..."
```

Новый терминал, потом `codex`. Либо `codex login --api-key "sk-..."`.

Проверить, что авторизация видна:

```powershell
python codex_ru_patcher.py status
```

## Десктоп

Отдельной настройки нет: приложение ходит на те же хосты, `hosts` системный,
роутер слушает локально. Запусти приложение после установки.

## Команды

```bat
python codex_ru_patcher.py install --upstream <url>   :: поставить
python codex_ru_patcher.py install --official         :: вернуть официальный config.toml
python codex_ru_patcher.py uninstall                  :: снять всё
python codex_ru_patcher.py status                     :: состояние и страна выхода
python codex_ru_patcher.py doctor                     :: сквозная диагностика
python codex_ru_patcher.py start / stop / restart     :: управление туннелем
python codex_ru_patcher.py run                        :: на переднем плане, с логом
python codex_ru_patcher.py hosts on|off               :: только hosts
python codex_ru_patcher.py node --list                :: серверы из подписки
python codex_ru_patcher.py node "Швейцария 2"         :: переключить сервер
python codex_ru_patcher.py node --auto                :: найти рабочий
python codex_ru_patcher.py gateway --base-url <url>   :: сторонний OpenAI-совместимый шлюз
python codex_ru_patcher.py gateway --restore          :: откатить gateway
```

## Диагностика

```powershell
python codex_ru_patcher.py doctor
```

```
== hosts ==
  OK   api.openai.com -> 127.0.0.1
  OK   chatgpt.com -> 127.0.0.1
== локальный порт ==
  OK   127.0.0.1:443
== сквозной TLS ==
  OK   api.openai.com: HTTP/1.1 421 Misdirected Request | cert: Google Trust Services
  OK   chatgpt.com: HTTP/1.1 200 OK | cert: Google Trust Services
== выход в интернет ==
  OK   CH / Geneva (203.0.113.77, AS00000 EXAMPLE)
== codex ==
  режим  : chatgpt (C:\Users\<you>\.codex\auth.json)
```

`421` и `403` — нормальный ответ на запрос без токена. Важно, что ответ пришёл и
сертификат настоящий.

Строка `выход в интернет` показывает страну. Если там `RU`, `BY`, `IR` или `KP`,
OpenAI запрос заблокирует:

```powershell
python codex_ru_patcher.py node --auto
```

| Симптом | Причина |
|---|---|
| `ConnectionRefusedError` | туннель не запущен → `start` |
| `TimeoutError` | канал не пропускает → проверь `--upstream` |
| `403 Country not supported`, `451` | выход в РФ → `node --auto` |
| `SSLCertVerificationError` | чужой IP в hosts или DNS-кеш → `ipconfig /flushdns` |
| `ssh завершился: Permission denied` | ключ не настроен |
| Порт 443 занят | `netstat -ano \| findstr :443`, освободить |

Логи: `%LOCALAPPDATA%\codex-ru\relay.log`

## Удаление

```powershell
.\uninstall.bat
```

Снимает `hosts`, задачу автозапуска, останавливает туннель, возвращает
`config.toml` из бэкапа. Исходный `hosts` остаётся рядом: `hosts.codex-ru.bak`.

## Ограничения

- Порт 443 на loopback должен быть свободен.
- UDP/QUIC не туннелируется, клиенты сами откатываются на TCP.
- `ssh`-режим требует вход по ключу: демон не может спросить пароль.
- Ротация токена ChatGPT идёт через `auth.openai.com`, он в списке хостов.
- Список хостов лежит в `%LOCALAPPDATA%\codex-ru\settings.json` (поле `hosts`).

## Структура

```
codex_ru_patcher.py      точка входа
codex_ru/
  cli.py                 команды
  relay.py               SNI-роутер
  sni.py                 разбор ClientHello
  upstream.py            direct / socks5 / http / https / ssh / wss / xray
  nodes.py               серверы из подписки, проверка, выбор
  ws.py                  RFC6455-клиент для Cloudflare Worker
  hosts.py               правка hosts с маркерами
  codexcfg.py            ~/.codex/config.toml и auth.json
  win.py                 админ, задача автозапуска, pid
  duplex.py              пайп
cloudflare/
  worker.js              TCP через WebSocket
  wrangler.toml
install.bat / uninstall.bat / codex-ru.bat
```

## Лицензия

MIT, см. `LICENSE`.

Проект не связан с OpenAI. Учитывай условия сервисов, которыми пользуешься.
