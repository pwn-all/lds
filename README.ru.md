<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img src="docs/assets/logo-light.svg" alt="Local Device Studio" width="520">
  </picture>
</p>

<p align="center"><b>Браузерные профили из захватов настоящих устройств.</b><br>
Личности Windows, macOS, Android и iPhone на своей машине, каждое значение задано внутри движка.</p>

<p align="center">
  <a href="LICENSE"><img alt="Лицензия: MIT" src="https://img.shields.io/badge/licence-MIT-2ea44f"></a>
  <a href="native/chromium/README.md"><img alt="LDS Chromium 158.0.8127.107" src="https://img.shields.io/badge/Chromium-158.0.8127.107-1a73e8"></a>
  <a href="native/webkit/README.md"><img alt="LDS WebKit 2.54.4" src="https://img.shields.io/badge/WebKit-2.54.4-7b3fe4"></a>
  <a href="#быстрый-старт"><img alt="Linux, Windows 11+, macOS на Apple Silicon" src="https://img.shields.io/badge/runs%20on-Linux%20%C2%B7%20Windows%2011%2B%20%C2%B7%20macOS%20arm64-555"></a>
  <img alt="Без облака, аккаунта и телеметрии" src="https://img.shields.io/badge/cloud-none-0a7f5a">
</p>

<p align="center"><a href="#быстрый-старт">Быстрый старт</a> · <a href="docs/GUIDE.md">Руководство</a> ·
<a href="docs/COMPARISON.md">Сравнение</a> · <a href="https://github.com/pwn-all/lds-capture">lds-capture</a> ·
<a href="README.md">English</a> · <b>Русский</b> · <a href="README.zh-CN.md">简体中文</a></p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/profiles-dark.png">
    <img src="docs/screenshots/profiles.png" alt="LDS: список профилей Windows, macOS, Android и iPhone, их сборки и сети" width="900">
  </picture>
</p>

**Local Device Studio (LDS)** — локальная студия браузерных профилей. Один раз снимите настоящий телефон, планшет или
компьютер его же браузером, и LDS соберёт профиль, который читается как это устройство: **LDS Chromium
158.0.8127.107** для личностей Chrome и **LDS WebKit 2.54.4** для Safari и iPhone. Значения задаются нативно внутри
движков, без внедрённого JavaScript. У каждого профиля своя сеть, а отчёт построчно говорит, что применено и что
применить нельзя. Всё работает на вашей машине: без аккаунта у вендора, без облака, без телеметрии.

## Что внутри

<table>
<tr>
<td width="50%" valign="top">

### 📱 Личности настоящих устройств
- Chrome на **Windows** и **macOS**, **Safari на macOS**, Chrome на **Android**, **iPhone** с Safari и Chrome на iOS
- Из захвата устройства: экран и окно, касания, датчики, шрифты, кодеки, графика, аудио, голоса, клавиатура,
  медиаустройства; или из шаблона
- Графика, звук и текст класса устройства, а не только его строки
- Свои шрифты Apple и Microsoft — только для личностей их ОС

</td>
<td width="50%" valign="top">

### 🔬 Device Lab
- Захват устройства по LAN, из файла или импорт экспорта [lds-capture](https://github.com/pwn-all/lds-capture) —
  страницы захвата в виде отдельного приложения
- Снимки не меняются; изменённые настройки — новый профиль
- Отчёт сессии: что запрошено, что увидела страница, и `MISMATCH` или `UNSUPPORTED` с причиной там, где есть разница
- Бенчмарки против устройства, скорость профиля подстраивается под него

</td>
</tr>
<tr>
<td valign="top">

### 🌐 Своя сеть у профиля
- Direct, HTTP(S), SOCKS4a, SOCKS5 с UDP, SSH на всех платформах; WireGuard и OpenVPN с kill switch на Linux
- WebRTC и QUIC идут по маршруту профиля; локальные адреса не раскрываются
- Часовой пояс, языки и местоположение могут следовать выходу прокси
- Встроенные проверки IP выхода, IPv6, DNS-резолверов, WebRTC и пояса

</td>
<td valign="top">

### 🛡️ Приватность по умолчанию
- Графическая идентичность устройства, никогда не машины
- Шум профиля в экспортах canvas, WebGL и аудио по желанию
- Блокировка трекеров, Global Privacy Control, Do Not Track, удаление параметров отслеживания
- Блокировка сторонних cookies, профили с паролем; защищённый контент выключен, пока профиль его не разрешит

</td>
</tr>
<tr>
<td valign="top">

### 🤖 Для ИИ-агентов
- MCP-сервер (HTTP и stdio) для Claude Code, Codex, Qwen Code, Cursor; те же инструменты как функции в стиле OpenAI
  для других моделей; SDK для Python, Node и Rust, REST API и CLI
- Playwright и Puppeteer через подключение с аутентификацией, без открытого порта отладки
- Live View с передачей человеку и ссылками на просмотр, запись сценариев
- Ввод и движения указателя в темпе человека для класса устройства

</td>
<td valign="top">

### 🔍 Честно и открыто
- У каждого параметра сказано, применён ли он; ничего не пропадает молча
- Сборки движков сверяются с контрольными суммами перед стартом профиля; стоковый Chrome не используется никогда
- Открыто всё: сервер, UI, изменения движков, рецепты сборки и тесты
- Виртуальные камеры (фото, видео, тестовая картинка, живой поток), микрофоны и динамики на всех платформах

</td>
</tr>
</table>

<table>
<tr>
<td width="50%"><img src="docs/screenshots/profile-device.png" alt="Редактор профиля: экран, платформа, CPU, память, касания и местоположение устройства"></td>
<td width="50%"><img src="docs/screenshots/live-view.png" alt="Live View запущенного профиля"></td>
</tr>
<tr>
<td align="center"><sub>Редактор профиля: значения устройства</sub></td>
<td align="center"><sub>Live View: смотреть, перехватить, вернуть агенту</sub></td>
</tr>
</table>

Ещё снимки экрана, светлая и тёмная тема: [docs/SCREENSHOTS.md](docs/SCREENSHOTS.md).

## Как это работает

```mermaid
flowchart LR
  A["📱 Ваше устройство<br/>страница захвата или lds-capture"] --> B["Снимок"]
  B --> C["Профиль"]
  N["🌐 Сеть профиля<br/>прокси · SSH · WireGuard · OpenVPN"] --> D
  N --> E
  C --> D["LDS Chromium 158"]
  C --> E["LDS WebKit 2.54"]
  D --> R["📋 Отчёт<br/>запрошено · наблюдается · применено"]
  E --> R
```

Личности Chrome работают как браузерные профили на LDS Chromium. Личности Safari и iPhone — как сессии Device Lab на
LDS WebKit, с live view и управлением агентом. Оба движка вы собираете из этого репозитория:
[native/chromium](native/chromium/README.md), [native/webkit](native/webkit/README.md).

## Платформы

| | Linux | Windows 11+ | macOS (Apple Silicon) |
|---|:---:|:---:|:---:|
| Личности Chrome: Windows, macOS, Android, раскладка iPhone | ✅ | ✅ | ✅ |
| Личности Safari и iPhone | ✅ | ✅ | ✅ |
| Device Lab: захват, профили, сессии, отчёты | ✅ | ✅ | ✅ |
| Live View, агенты (MCP, REST, CLI, Playwright/Puppeteer) | ✅ | ✅ | ✅ |
| Прокси и SSH, WebRTC и QUIC через них, проверки сети | ✅ | ✅ | ✅ |
| Блокировка трекеров и защита приватности | ✅ | ✅ | ✅ |
| Виртуальные камеры: фото, видео, тестовая картинка, живой поток | ✅ | ✅ | ✅ |
| Виртуальный микрофон и динамики | ✅ | ✅ | ✅ |
| Свои шрифты для каждой личности | ✅ | ✅ | ✅ |
| Окно браузера на вашем рабочем столе | ✅ | ✅ | ✅ |
| Изоляция сети профиля с kill switch, WireGuard, OpenVPN | ✅ | — | — |
| Виртуальная камера, видимая другим приложениям; своя камера машины в профиле | ✅ | — | — |
| Профили Android Emulator | ✅ (KVM) | ещё не проверено | ещё не проверено |

## Сравнение

Живые прогоны 2026-11-29 – 2026-12-02 на хостах Windows и macOS: личность продукта по умолчанию для класса
устройства, четыре публичных детектора и проба лжи. Полная таблица, метод и оговорки:
[docs/COMPARISON.md](docs/COMPARISON.md) (на английском).

| Продукт | Движок | Windows | macOS | Android | iPhone | Проба лжи | Исходники |
|---|---|:---:|:---:|:---:|:---:|:---:|---|
| **LDS** | Chromium 158.0.8127.107, WebKit 2.54 | 🟢 🟢 100 | 🟢 🟢 100 | 🟢 🟢 100 | Safari 🟢 ⚪ 100, Chrome на iOS 🔴¹ ⚪ 100 | чисто у всех личностей | открыты, собираете сами |
| Multilogin X | Mimic 157.4 | 🔴 🟢 100 | 🔴 🔴 90² | нет на проверенном тарифе | — | флаги | закрыты |
| GoLogin | Orbita 157.0.8103.39 | 🟢 🟢 100 | 🟢 🔴 100 | 🟢 🔴 95 | — | флаги | закрыты |
| AdsPower | SunBrowser 157.0.8103.15 | 🔴 🟢 100 | 🟢 🟢 100 | 🟢 ⚪ 100 | Chrome на iOS ⚪ 🔴 100 | флаги | закрыты |
| Dolphin{anty} | Anty 158.0.8127.89 | 🔴 🔴 100 | 🟢 🔴 90² | — | — | флаги | закрыты |
| Kameleo | Chroma 158.0.8127.37 | 🔴 🔴 95 | 🔴 🔴 90² | 🟢 🟢 95 | Safari 🟢 ⚪ 100 | флаги | закрыты |
| Octo Browser | Octium 158.0.8127.37 | 🟢 🟢 95 | 🟢 🔴 90² | 🟢 🟢 95 | — | чисто на десктопе | закрыты |
| Undetectable | Chromium 158.0.8127.37 | 🟢 🟢 90 | 🟢 🔴 100 | ⚪ 🟢 100 | Chrome на iOS 🟢 ⚪ 100 | флаги | закрыты |
| Linken Sphere | ls.exe 158.0.8127.43 | 🟢 🟢 95 | 🟢 🔴 90² | нет на проверенном тарифе | нет на проверенном тарифе | чисто на десктопе | закрыты |
| Fury | 158.0.8127.89 | 🟢 🟢 100 | 🟢 🔴 100 | 🟢 🟢 100 | — | флаги (шум) | патчи открыты, движок — бинарник |
| Donut Browser | Wayfern 156.0.8078.86 | 🟢 🟢 100 | нет на проверенном тарифе | нет на проверенном тарифе | нет на проверенном тарифе | флаги | приложение открыто, движок закрыт |

<sub>Клетка: iphey · Pixelscan · балл BrowserScan в %. 🟢 согласовано, 🔴 флаг, ⚪ нет вердикта, — такой личности нет.
Проба лжи: согласуются ли между собой значения, которые читает страница. ¹ Настоящий iPhone с Chrome на iOS получает
тот же вердикт iphey. ² 5 баллов сняты за смену выхода посреди сессии конкурента — артефакт прогона.
Вердикт детектора мало что доказывает; LDS не обещает необнаружимости.</sub>

## Быстрый старт

Установщиков и подписанных приложений у LDS нет: оба движка вы собираете из исходников по рецептам этого репозитория,
затем ставите сервер через pip. Сборка занимает часы (один Chromium — около 4 часов на 8 ядрах и 25 ГБ диска),
пересборка после обновления — от минут до часа.

На любой ОС нужны Python 3.12+, Node.js 20+ (для веб-интерфейса), Git и инструменты сборки ОС ниже.

<details open>
<summary><b>Ubuntu 26.04</b> (эталонная платформа)</summary>

```sh
git clone https://github.com/pwn-all/lds lds && cd lds
native/chromium/build.sh ~/chromium-build /opt/lds-chromium-158.0.8127.107      # ~4 ч на 8 ядрах
sudo native/webkit/build.sh        # личности Safari и iPhone: скачивает webkit2gtk 2.54.4 Debian, ~10 ч CPU
sudo apt install python3-venv ffmpeg fontconfig xvfb wireguard-tools openvpn nftables iproute2
(cd frontend && npm ci && npm run build)
python3 -m venv ~/.local/share/lds-venv && ~/.local/share/lds-venv/bin/pip install '.[tls]'
~/.local/share/lds-venv/bin/lds doctor     # проверяет сборки, песочницу, сетевые инструменты, шрифты
~/.local/share/lds-venv/bin/lds serve      # http://127.0.0.1:8765, печатает одноразовую ссылку настройки
```

Изоляции сети профиля, WireGuard, OpenVPN и общесистемной виртуальной камере нужен привилегированный helper; песочнице
браузера на Ubuntu — профиль AppArmor: [docs/INSTALL.md](docs/INSTALL.md) (на английском).

</details>

<details>
<summary><b>Fedora / Fedora Silverblue</b></summary>

Рецепты сборки для Linux используют библиотеки Ubuntu 26.04: собирайте в `toolbox` или `distrobox` с Ubuntu 26.04,
а LDS запускайте на хосте из `/var/opt` и домашнего каталога (без камеры, видимой другим приложениям).

```sh
toolbox create --distro ubuntu --release 26.04 lds-build && toolbox enter lds-build
# внутри: шаги для Ubuntu выше до `lds serve`
```

</details>

<details>
<summary><b>Windows 11+</b></summary>

Visual Studio 2026 (Build Tools) с «Desktop development with C++» и ATL, Git, Python 3.12+ и Node.js; около 30 ГБ на
исходники Chromium.

```bat
git clone https://github.com/pwn-all/lds lds && cd lds
powershell -File native\chromium\win\setup.ps1 -Root C:\cr
native\chromium\win\build.cmd C:\cr 16 %ProgramData%\LDS\lds-chromium-158.0.8127.107
rem LDS WebKit: сначала вспомогательные сборки, см. native\webkit\README.md
powershell -File native\webkit\win\setup.ps1 -Src C:\wk\WebKit
native\webkit\win\build.cmd C:\wk\WebKit 16
py native\webkit\win\manifest.py C:\wk\WebKit
set LDS_WEBKIT_PREFIX=C:\wk\WebKit\WebKitBuild\Release
cd frontend && npm ci && npm run build && cd ..
py -3.12 -m venv %LOCALAPPDATA%\lds-venv && %LOCALAPPDATA%\lds-venv\Scripts\pip install .[tls]
%LOCALAPPDATA%\lds-venv\Scripts\lds serve
```

Требования и куда попадают сборки: [native/chromium](native/chromium/README.md#windows-11),
[native/webkit](native/webkit/README.md#windows-11).

</details>

<details>
<summary><b>macOS на Apple Silicon</b></summary>

Xcode (не только Command Line Tools), Python 3.12+ и Node.js. Mac на Intel не поддерживаются.

```sh
git clone https://github.com/pwn-all/lds lds && cd lds
native/chromium/mac/build.sh ~/cr 6 ~/Library/Application\ Support/LDS/lds-chromium-158.0.8127.107
(cd frontend && npm ci && npm run build)
python3 -m venv ~/.local/share/lds-venv && ~/.local/share/lds-venv/bin/pip install '.[tls]'
~/.local/share/lds-venv/bin/lds serve
```

LDS WebKit для личностей Safari на macOS: [native/webkit](native/webkit/README.md#macos-apple-silicon).

</details>

Затем откройте напечатанную ссылку, создайте администратора, снимите устройство в **Device Lab → Capture** (или
импортируйте экспорт lds-capture) и соберите из него профиль. По шагам: [docs/GUIDE.md](docs/GUIDE.md).

## Важно знать

- **Не невидимка и не средство анонимности.** Каждый профиль — одна согласованная личность. LDS воспроизводит то, что
  может измерить, и говорит, чего не может; он никогда не утверждает, что *он и есть* физическое устройство.
- **Собираете вы.** Бинарники, установщики и подписанные приложения не публикуются; рецепты фиксируют и проверяют
  каждый вход.
- **Кое-что остаётся от машины.** Графику, которой у машины нет, рисует программный рендерер, а на Mac личности
  Windows не воспроизводятся точно: запускайте их на Linux или Windows. Отчёт помечает каждую такую строку.
- **Шрифты — ваши.** LDS не поставляет шрифтов Apple и Microsoft: `lds fonts import ПУТЬ...` копирует ваши файлы (со
  своего Mac или ПК с Windows); их лицензия — ваша ответственность. На macOS 26+ импортируйте и
  `/System/Library/PrivateFrameworks/FontServices.framework/Resources/Reserved/PingFangUI.ttc` (китайский текст).
- **Документация** на английском; полные результаты и оговорки — в [сравнении](docs/COMPARISON.md).

## Документация

| | |
|---|---|
| [Установка](docs/INSTALL.md) · [Руководство](docs/GUIDE.md) · [Конфигурация](docs/CONFIGURATION.md) · [Неполадки](docs/TROUBLESHOOTING.md) | установка и повседневные задачи |
| [API](docs/API.md) · [ИИ-агенты](docs/AGENTS.md) | REST, MCP, SDK |
| [Сборка Chromium](native/chromium/README.md) · [Сборка WebKit](native/webkit/README.md) | оба движка, по платформам |
| [Сравнение](docs/COMPARISON.md) · [Снимки экрана](docs/SCREENSHOTS.md) | LDS рядом с другими инструментами; интерфейс |
| [Безопасность](SECURITY.md) · [Разработка](docs/DEVELOPMENT.md) | сообщить об уязвимости; тесты и участие |
| [lds-capture](https://github.com/pwn-all/lds-capture) | страница захвата как отдельное приложение: GitHub Pages или свой сервер |

## Отказ от ответственности

LDS предназначен только для законных исследований, тестирования, обучения и защиты приватности. Он публикуется в виде
исходного кода, без гарантий, и только вы отвечаете за то, как собираете и используете его; названия сторонних
продуктов — товарные знаки их владельцев, а результаты тестов описывают конкретные проверки в конкретные даты. Если вы
снимаете устройства других людей, вы — контролёр этих данных. Перед использованием прочитайте полный текст
[DISCLAIMER.md](DISCLAIMER.md) (на английском).

## Лицензия

MIT, см. [LICENSE](LICENSE). Сторонние части и их условия: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
