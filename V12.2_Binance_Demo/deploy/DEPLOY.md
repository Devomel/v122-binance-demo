# Розгортання V12.2 на VPS

## Сервер
- **Основний:** Hetzner Cloud, CX23 (2 vCPU, 4 GB, ~€5.49/міс + IPv4). Локація Nuremberg або Falkenstein. Ubuntu 24.04.
- **Якщо CX23 недоступний:** Hetzner CPX22 (~€8/міс) або Vultr Cloud Compute 1 GB, Frankfurt (~$5/міс).
- **Не обирати США** (Binance блокує американські IP).

## Кроки
1. Створити сервер: Ubuntu 24.04, додати свій SSH-ключ (`cat ~/.ssh/id_ed25519.pub`; якщо ключа немає, спершу виконати `ssh-keygen -t ed25519`).
2. Локально:
   ```
   cd ~/code/maxtrade/V12.2_Binance_Demo
   ./deploy/upload.sh root@IP
   ssh root@IP 'bash /root/v122_upload/deploy/server_setup.sh'
   ```
   Скрипт попросить Demo API Key і Secret (ввід прихований). Ключі зберігаються в `/etc/v122/keys.env` з доступом лише для root. Наприкінці він сам виконає read-only перевірку.
3. Старт: `ssh root@IP v122ctl start`.

## Керування (на сервері)
| Команда | Що робить |
|---|---|
| `v122ctl status` | чи працює бот |
| `v122ctl log` | живий лог (вихід: Ctrl+C) |
| `v122ctl events 50` | останні 50 подій / сигналів |
| `v122ctl fills` | фактичні угоди, комісії, PnL |
| `v122ctl stop` | м'яка зупинка: скасувати входи, закрити позиції бота, дочекатися STOP_COMPLETE |
| `v122ctl kill` | жорстка зупинка процесу (ордери/SL/TP на Demo можуть залишитися) |

Забрати журнали собі: `scp root@IP:/opt/v122/{events,fills}.csv .`

## Дашборд
Сервіс `v122-dash`. Він лише читає дані: файли бота, ціни Binance кожні 2 с, рахунок кожні 5 с, у браузер усе приходить потоком (SSE). Слухає тільки `127.0.0.1:8080`.
Публічно: https://bot.marmax.site — Caddy (Let's Encrypt HTTPS + пароль, логін `admin`), налаштовується `caddy_setup.sh <домен>`; новий пароль: `NEW_PASSWORD=1 bash caddy_setup.sh <домен>`.
Запасний вхід з ноутбука: `ssh -N -L 8080:localhost:8080 root@IP`, потім у браузері `http://localhost:8080`.
Історію балансу дашборд пише сам у `/opt/v122/dashboard/data/balance.csv`, точка кожні 5 хв.

## Поведінка
- Після збою або перезавантаження сервера бот сам перезапускається через 60 с і продовжує зі `state.json`.
- Після `v122ctl stop` бот лишається вимкненим до наступного `v122ctl start`.
- Оновлення коду: знову виконати `upload.sh` і `server_setup.sh` (ключі й `state.json` не перезаписуються), потім `systemctl restart v122`.
- Не торгувати вручну на парах бота (SYMBOLS у v122_demo.py) на цьому демо-акаунті і не запускати бот одночасно локально.
