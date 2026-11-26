# Как всё запустить — простыми словами

Нужно три вещи:

1. **Python** — поставь с python.org, при установке галочка «Add Python to PATH».
2. **Папка с патчером** — распакуй архив, например в `C:\codex-patcher`.
3. **Один канал наружу** — подписка, VPS, прокси или Cloudflare. Без него никак:
   OpenAI не пускает российские адреса, и туннелю надо через что-то выйти.

> Главное правило: **выход должен быть не в Россию.** С российского адреса
> OpenAI отвечает `403 Country not supported`, и Codex просто висит.

Выбери канал: **А** (есть подписка), **Б** (свой VPS), **В** (готовый прокси),
**Г** (Cloudflare, без сервера).

---

## Вариант А. Есть подписка (Happ, Tesla, любой vless)

Самый простой путь.

```powershell
cd C:\codex-patcher
.\install.bat --official --upstream xray:auto
```

Патчер найдёт ссылку на подписку в логах Happ, выберет зарубежный сервер и
проверит, что OpenAI отвечает.

Если сервер не подошёл:

```powershell
python codex_ru_patcher.py node --list     # все серверы и страны
python codex_ru_patcher.py node --auto     # пусть выберет сам
python codex_ru_patcher.py node "Швейцария 2"
```

Серверы с пометкой `<- OpenAI не работает` не выбирай.

---

## Вариант Б. Свой VPS

Нужен любой сервер за границей: Hetzner, DigitalOcean, Aeza, да любой хостер.
Ubuntu 22 или 24. Запиши **IP** и **пароль root** — они придут в письме.

### Б1. Сделай ключ (один раз)

```powershell
ssh-keygen -t ed25519 -C codex
```

Три раза Enter (пароль на ключ не ставь — иначе демон не сможет его
использовать). Если файл уже есть и спрашивает перезаписать — жми `n`.

### Б2. Закинь ключ на сервер (один раз)

```powershell
scp "$env:USERPROFILE\.ssh\id_ed25519.pub" root@IP_СЕРВЕРА:/root/.ssh/authorized_keys
```

Спросит пароль root — введи тот, что в письме. Больше пароль не нужен.

Проверка:

```powershell
ssh root@IP_СЕРВЕРА
```

Должен зайти **без пароля**. Выйди: `exit`.

### Б3. Поставь патч

```powershell
cd C:\codex-patcher
.\install.bat --official --upstream ssh://root@IP_СЕРВЕРА
```

Выскочит UAC → **Да**. Это единственный раз, когда нужны права админа: патчится
`hosts`.

---

## Вариант В. Готовый прокси

Если есть SOCKS5 или HTTP-прокси, который достает до OpenAI:

```powershell
cd C:\codex-patcher
.\install.bat --official --upstream socks5://ЛОГИН:ПАРОЛЬ@ХОСТ:1080
```

HTTP-прокси — так же, только `http://` в начале.

---

## Вариант Г. Cloudflare Worker (без VPS)

Бесплатно. Нужен аккаунт Cloudflare (регистрация 2 минуты) и Node.

```powershell
cd C:\codex-patcher\cloudflare
npx wrangler login
npx wrangler deploy
npx wrangler secret put TOKEN
```

- `wrangler login` откроет браузер, войди.
- `wrangler deploy` покажет адрес вида
  `https://codex-patcher.твой-субдомен.workers.dev` — **скопируй его**.
- `secret put TOKEN` попросит строку — придумай длинную, например
  `k7f2m9q4x1v8` — и запомни её.

Теперь поставь патч. В адресе замени `https` на `wss` и допиши `/tunnel?token=`:

```powershell
cd C:\codex-patcher
.\install.bat --official --upstream "wss://codex-patcher.твой-субдомен.workers.dev/tunnel?token=k7f2m9q4x1v8"
```

---

## Что должно появиться на экране

```
[+] hosts: 4 хостов -> 127.0.0.1
[+] автозапуск при входе: задача CodexRuRelay
[+] туннель запущен, pid 12345
[+] слушает 127.0.0.1:443, апстрим: ssh://root@...
[+] сквозная проверка: HTTP/1.1 421 Misdirected Request | cert: Google Trust Services
```

Последняя строка — главная. `421` или `403` — это **хорошо**, так сервер отвечает
на запрос без токена. Плохо — если там `FAIL`: канал не пропускает.

---

## Вход в Codex

### Если аккаунт ChatGPT

```powershell
codex login
```

Откроется браузер на `auth.openai.com`. Войди как обычно. Всё, токены
сохранились в `~/.codex/auth.json`.

### Если API-ключ

```powershell
setx OPENAI_API_KEY "sk-твой-ключ"
```

Закрой терминал, открой новый (иначе переменная не подхватится), потом `codex`.

---

## Проверка

```powershell
codex
```

Спроси что угодно. Если ответил — работает.

Полная диагностика:

```powershell
cd C:\codex-patcher
python codex_ru_patcher.py doctor
```

Всё должно быть `OK`, а в строке `выход в интернет` — не `RU`.

---

## Десктоп

Просто запусти приложение. Настраивать ничего не надо — оно ходит по тем же
адресам, а `hosts` правится системно.

---

## Каждый день

**Ничего.** Туннель стартует сам при входе в систему.

Если хочешь убедиться, что живой:

```powershell
cd C:\codex-patcher
python codex_ru_patcher.py status
```

```
туннель      : pid 12345
порт открыт  : да
выход        : CH / Geneva
```

---

## Если что-то сломалось

| Что видишь | Что делать |
|---|---|
| Codex висит, в логе `451` или `403 Country not supported` | выход в Россию → `python codex_ru_patcher.py node --auto` |
| `ConnectionRefusedError` в doctor | туннель стоит → `python codex_ru_patcher.py start` |
| `TimeoutError` в doctor | канал отвалился → проверь, жив ли сервер/прокси |
| `ssh завершился: Permission denied` | ключ не долетел → повтори Б2 |
| Браузер не открывает `chatgpt.com` | это норма: сайт тоже идёт через туннель. Не работает — значит туннель лежит, `start` |
| Совсем всё сломалось | `.\uninstall.bat` — вернет как было |

Логи, если надо копать:

```powershell
notepad "$env:LOCALAPPDATA\codex-ru\relay.log"
```

---

## Сменить сервер потом

Если канал — подписка (`xray:auto`):

```powershell
python codex_ru_patcher.py node --auto
```

Если VPS или прокси — запусти `.\install.bat` заново с новым адресом: он
перезапишет настройки и перезапустит туннель.

## Снять всё

```powershell
cd C:\codex-patcher
.\uninstall.bat
```

Уберет `hosts`, автозапуск, остановит туннель, вернет старый `config.toml`.

---

## Про `--official`

Если в `~/.codex/config.toml` прописан сторонний шлюз (`base_url` на другой
сервис), Codex ходит мимо OpenAI, и туннель ему не нужен. Флаг `--official`
возвращает конфиг на официальные адреса.

Старый конфиг не теряется — лежит в `~/.codex/config.toml.codex-ru.bak`,
`.\uninstall.bat` его вернет.
