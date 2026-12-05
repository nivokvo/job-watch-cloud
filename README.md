# job-watch-cloud

**English.** I'm Gleb, a second-year math student in Minsk. This repo is the cloud half of an LLM agent that looks for remote work for me: it scores job postings against a rules file with Claude Opus, writes a cover letter, applies, and answers employers' chat messages. It runs on GitHub Actions and a Cloudflare Worker while my laptop sleeps. Since 5 October it has sent 227 applications. A person answered 23 of them, and there are no offers yet. Tests run on every push, and the live numbers are at https://nivokvo.github.io/job-agent/. I write the tasks, rules and checks; Claude Code writes the code.

## Что это

Агент ищет мне удалённую работу. Демон на ноутбуке читает новые вакансии, а когда ноутбук спит, то же делают Cloudflare Worker и GitHub Actions из этого репозитория. Для каждой вакансии Claude Opus ставит оценку по файлу правил `rubric.md` и пишет сопроводительное письмо. Отклик отправляет headless-браузер. Ответы работодателей в чате агент читает целиком и отвечает сам, если вопрос простой.

Цифры на 5 декабря, из логов: 227 откликов с 5 октября, на 23 из них человек ответил по существу, офферов 0. Живая страница с графиками обновляется раз в час: https://nivokvo.github.io/job-agent/

## Как устроены ответы работодателям

1. `cloud_apply/replier.py` читает весь чат. Однажды бот написал в уже закрытую вакансию, после этого другого порядка нет.
2. Opus пишет черновик, используя только факты из `me.md` и `resume.md`.
3. Вторая проверка Opus ищет в черновике выдуманные факты и новые обещания.
4. Сам бот отправляет ответ, только если проверка пройдена, ответ короткий и в этом чате он написал меньше трёх сообщений. Остальное приходит мне в Telegram карточкой с кнопками.
5. Приглашение на собеседование, тестовое и оффер агент сам не обрабатывает: чат остаётся мне.

Капчу агент не решает. Когда rabota.by показывает её, отклики встают на паузу, и я дописываю их руками.

## Тесты

Тесты в `cloud_apply/test_replier.py` и `test_run.py` проверяют защиты автоответа: письмо без текста не отправляется, выдуманный факт блокирует ответ, лимит сообщений в чате соблюдается. Сеть, Claude и браузер в тестах подменены, ключи не нужны. Запуск: `python3 cloud_apply/test_replier.py` и `python3 cloud_apply/test_run.py`. GitHub Actions гоняет их на каждый пуш (`.github/workflows/tests.yml`).

## Что агент о себе измерил

- Оценка Opus «насколько вакансия подходит» не предсказывает приглашения: AUC 0,497 на 204 откликах с понятным исходом (монета даёт 0,5).
- Маленькая логистическая регрессия `cloud_apply/model.py` с ручными стартовыми весами даёт 0,632 на проверке по кускам. Положительных исходов 25, поэтому один новый ответ заметно двигает цифру.
- Оба числа пересчитываются каждый день и лежат в `model.json`.

## Файлы

- `rubric.md`: единственная копия правил оценки и писем.
- `resume.md`, `me.md`: что бот вправе сказать обо мне.
- `cloud_apply/pick.py`: решает, откликаться ли. Оценка 6 и выше идёт в отклик, плюс до трёх в день из пограничных, которые выбирает модель.
- `cloud_apply/run.py`, `apply.py`, `replier.py`: оценка и письмо, отклик, ответы в чате.
- `.github/workflows/`: отклики, проверка чатов раз в 20 минут, тесты.

Ключи и сессия браузера лежат в GitHub Secrets. Логи здесь публичные, поэтому скрипты печатают только номера и числа.

## Контакты

Telegram @nivokvo, почта nivokvo@icloud.com. Ищу удалённую работу джуна: ML, LLM, агенты, тестирование, данные.
