"""No real letters or employers; safety checks are explicit, not style evasion."""
from employment_letter import genuine_candidate_letter as ok
for text in ('Здравствуйте. Прикладная автоматизация интересна; в своём проекте настроил интеграции. Готов выполнить тестовое задание, если оно предусмотрено отбором.',
             'Здравствуйте. Работал над платным проектом для клиента в прошлом.',
             'Здравствуйте. Раньше разрабатывал коммерческие проекты. Прошу рассмотреть резюме на вакансию.'):
    assert ok(text),text
for text in ('Предлагаю вам свои услуги.', 'Отправлю коммерческое предложение.', 'Сделаю вам сайт за 500 рублей.', 'Предлагаю платный пилот вместо тестового.', 'Order my services.'):
    assert not ok(text),text
print('PASS: explicit commercial offers rejected; genuine application/test willingness preserved')
