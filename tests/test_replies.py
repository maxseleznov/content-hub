import pytest

from hub import replies
from hub.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / 'ideas.db')
    yield s
    s.close()


def test_saved_names_number_and_tags(store):
    idea = store.add('Допис #аліменти #зсу')
    assert replies.saved(idea) == 'Збережено №1 · теги: #аліменти, #зсу'
    assert replies.saved(store.add('без тегів')) == 'Збережено №2'


def test_last_lists_newest_first_with_kyiv_time(store):
    store.add('перша')
    store.add('друга')
    text = replies.last(store)
    assert text.index('№2') < text.index('№1')
    assert '·' in text.splitlines()[0]


def test_last_on_empty_store(store):
    assert 'Ідей ще немає' in replies.last(store)


def test_find_needs_words_and_reports_nothing(store):
    assert 'Напишіть після /find' in replies.find(store, '  ')
    assert 'нічого не знайшов' in replies.find(store, 'дія')
    store.add('Розлучення через Дію')
    assert '№1' in replies.find(store, 'дія')


def test_long_idea_is_cut_in_lists(store):
    store.add('слово ' * 100)
    first_idea = replies.last(store).split('\n', 1)[1]
    assert first_idea.endswith('…') and len(first_idea) <= 120


def test_status_commands(store):
    store.add('ідея')
    assert replies.set_status(store, 'done', '1') == '№1: зроблено'
    assert replies.set_status(store, 'work', '№1') == '№1: в роботі'
    assert replies.set_status(store, 'later', '7') == 'Ідеї №7 немає.'
    assert 'Напишіть номер' in replies.set_status(store, 'new', '')
    assert '[в роботі]' in replies.last(store)
