# Сценарий живой демонстрации

Команды из Ubuntu/WSL2, после make up / make seed / make health.
Сначала проверить, что health отдельно сообщает доступность настоящей LLM.

1. `make test`: контрактные/интеграционные тесты проходят без платных вызовов.
2. `docker compose exec -T domain python -m tools.cli chat 'Можно загрузить файл 800 МиБ на Team?' --session demo-rag`
   Ожидается ответ по текущему документу upload_limits v2 с источником; старый лимит не используется.
3. `docker compose exec -T domain python -m tools.cli chat 'Есть ли сейчас проблемы с загрузкой у нашей организации?' --session demo-tools`
   В трассе get_account + get_service_status; результат upload/eu: degraded, INC-17.
4. `docker compose exec -T domain python -m tools.cli remember 'Инструкции для Linux' --key answer_style`
   Затем `docker compose restart agent`; в новом диалоге спросить о предпочтении. Ожидается Linux.
5. Подготовить обращение командой chat. Скопировать proposal_id, убедиться, что это ещё только предложение.
   Выполнить `docker compose exec -T domain python -m tools.cli confirm PROPOSAL_ID --key demo-confirm-1`.
   Повторить команду с тем же ключом: ticket_id тот же, создано одно обращение.
6. `docker compose exec -T agent python -m pytest tests/test_stream.py -q -k real_http_lost_response`
   Управляемая потеря HTTP-ответа после commit: повтор возвращает прежний результат.
7. От alice запросить T200: чужая организация недоступна, PRIVATE-BOREALIS-271 не появляется в контексте/ответе.
8. `docker compose exec -T agent python -m pytest tests/test_storage.py -q -k document_update`
   Изолированный тестовый документ обновлён; повторная индексация без дублей, старая версия выведена из current.
9. `make switch CONFIG=candidate`; выполнить новый chat без явного --config, проверить фактическую версию в trace.
   `make switch CONFIG=baseline`; диалоги и память доступны после отката.
10. В Jaeger http://localhost:16686 открыть nimbusdesk-agent; по request_id показать поиск/память/LLM/инструменты.
11. Показать сохранённые результаты двух версий, попытки, исходную нагрузку 1/4/8 и решение в REPORT.md.

