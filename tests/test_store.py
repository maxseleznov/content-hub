import pytest

from hub.store import STATUSES, Store, match_query, tags_of


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / 'ideas.db')
    yield s
    s.close()


def test_tags_come_from_hashwords_once_and_lowercase():
    assert tags_of('Стаття про #Аліменти і #ЗСУ, ще раз #аліменти') == ['аліменти', 'зсу']


def test_add_keeps_text_and_tags(store):
    idea = store.add('  Допис про розлучення з військовим #зсу  ', tg_chat=1, tg_message=10)
    assert idea.id == 1
    assert idea.text == 'Допис про розлучення з військовим #зсу'
    assert idea.tags == ['зсу']
    assert idea.status == 'нова'
    assert idea.source == 'telegram'


def test_empty_idea_is_refused(store):
    with pytest.raises(ValueError):
        store.add('   ')


def test_search_finds_other_endings_and_ignores_case(store):
    a = store.add('Як стягнути аліменти з військового')
    store.add('Розлучення через Дію: черга')
    assert [i.id for i in store.search('аліментів')] == [a.id]
    assert [i.id for i in store.search('ВІЙСЬКОВИЙ')] == [a.id]


def test_search_needs_every_word(store):
    store.add('Розлучення онлайн для тих, хто за кордоном')
    store.add('Розлучення через Дію')
    found = store.search('розлучення кордон')
    assert len(found) == 1 and 'кордоном' in found[0].text


def test_search_by_tag_status_and_dates(store):
    a = store.add('Перша #ідея')
    b = store.add('Друга #реклама')
    store.update(b.id, status='в роботі')
    assert [i.id for i in store.search(tag='#Ідея')] == [a.id]
    assert [i.id for i in store.search(status='в роботі')] == [b.id]
    assert store.search(since='2999-01-01') == []
    assert len(store.search(until='2999-01-01')) == 2


def test_query_of_only_symbols_finds_nothing(store):
    store.add('Щось')
    assert match_query('?!') is None
    assert store.search('?!') == []


def test_quotes_in_query_do_not_break_search(store):
    store.add('Стаття «Дія» і "черга"')
    assert len(store.search('"черга')) == 1


def test_edit_from_telegram_replaces_text_and_its_tags_but_keeps_claudes(store):
    idea = store.add('Ідея #старий', tg_chat=5, tg_message=7)
    store.update(idea.id, add_tags=['від-claude'])
    edited = store.replace_from_telegram(5, 7, 'Ідея виправлена #новий')
    assert edited.text == 'Ідея виправлена #новий'
    assert edited.tags == ['новий', 'від-claude']
    assert store.search('виправлена')[0].id == idea.id
    assert store.search('старий') == []


def test_edit_of_unknown_message_changes_nothing(store):
    assert store.replace_from_telegram(5, 999, 'текст') is None


def test_update_status_note_and_tags(store):
    idea = store.add('Ідея #a #b')
    idea = store.update(idea.id, status='зроблено', note='вийшов допис 1.12', add_tags=['c'], remove_tags=['#a'])
    assert idea.status == 'зроблено'
    assert idea.note == 'вийшов допис 1.12'
    assert idea.tags == ['b', 'c']
    assert store.search('допис')[0].id == idea.id


def test_update_rejects_unknown_status_and_idea(store):
    idea = store.add('x')
    with pytest.raises(ValueError):
        store.update(idea.id, status='готово')
    with pytest.raises(KeyError):
        store.update(999, status=STATUSES[0])


def test_recent_is_newest_first(store):
    ids = [store.add(f'ідея {n}').id for n in range(3)]
    assert [i.id for i in store.recent(2)] == [ids[2], ids[1]]


def test_backup_is_a_full_copy(store, tmp_path):
    store.add('збережи мене')
    store.backup(tmp_path / 'copy.db')
    copy = Store(tmp_path / 'copy.db')
    assert copy.search('збережи')[0].text == 'збережи мене'
    copy.close()
