import test from 'node:test';
import assert from 'node:assert/strict';
import {chosenItems, librarianReview, librarianReviewState, plainValue} from '../static/js/components/librarian-central-approval.js';

const ONE = {librarian_label: 'Password librarian', machine: 'Alpha', title: 'Password found in a session log', facts: [{label: 'Session', value: 'Lending desk'}],
  effect: 'What follows.', yes: 'Redact', no: 'Not a password', items: [{finding: 'secrets:a', line: 'Password \u00b7 Lending desk'}]};
const MANY = {...ONE, title: '2 passwords found in session logs', facts: [], items: [...ONE.items, {finding: 'secrets:b', line: 'API key \u00b7 Payments'}]};

test('one result: its facts, its line, and the librarian\u2019s own two buttons', () => {
  const {review} = librarianReview(ONE, {'secrets:a': 'password: [redacted]'});
  assert.deepEqual(review.fields.map(f => [f.label, f.value]), [['Session', 'Lending desk'], ['Text', 'password: [redacted]']]);
  assert.deepEqual([review.title, review.primaryLabel, review.secondaryLabel, review.requester.byline], [ONE.title, 'Redact', 'Not a password', 'Alpha']);
  assert.deepEqual(chosenItems(review.fields), {});
});

test('several: a list, all ticked, and what is unticked is left out of the yes', () => {
  const {review} = librarianReview(MANY, {'secrets:b': 'key = [redacted]'});
  assert.deepEqual(review.fields.map(f => [f.control, f.label, f.value, f.checked]),
    [['choice', 'Password \u00b7 Lending desk', '', true], ['choice', 'API key \u00b7 Payments', 'key = [redacted]', true]]);
  assert.equal(review.secondaryLabel, 'None of them');
  assert.deepEqual(chosenItems(review.fields), {});
  review.fields[0].checked = false;
  assert.deepEqual(chosenItems(review.fields), {items: ['secrets:b']});
});

test('a decided request says what was done', () => {
  assert.equal(librarianReviewState({state: 'done', words: 'Redacted in 1 session log'}, []), 'Redacted in 1 session log');
  assert.equal(librarianReviewState({state: 'pending'}, ['granted', 'declined']), '');
  assert.equal(librarianReviewState(null, []), 'This request is no longer available.');
});

test('a moment is written in the reader\u2019s own time, and what is to be known now stands first', () => {
  assert.equal(plainValue('2027-01-02T03:04:05Z'), new Date('2027-01-02T03:04:05Z').toLocaleString(undefined, {day: 'numeric', month: 'long', hour: 'numeric', minute: '2-digit'}));
  assert.equal(plainValue('Lending desk'), 'Lending desk');
  assert.equal(plainValue('2027-99-99T00:00:00Z'), '2027-99-99T00:00:00Z');
  assert.equal(librarianReview(ONE, {}, '', 'The session is still running.').review.effect, 'The session is still running. What follows.');
});
