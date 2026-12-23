/* What the server says to an answer, a taking back or a dismissal: the rule of asks.py, for the played servers of these tests. One answer stands
 * until it is taken back; the same number gets the first result; and what was meant for another answer is told, with the one that stands. */
'use strict';
exports.make = (stored, answerOf) => (path, body) => {
  const what = path.split('/').pop(); if (!/^(answer|revert|dismiss)$/.test(what) || stored().some(x => x.body.n === body.n)) return null;
  const acts = stored().filter(x => x.body.ask === body.ask && /(answer|revert)$/.test(x.path)), last = acts[acts.length - 1], stands = last && last.path.endsWith('answer') ? last.body : null;
  if (what !== 'answer' && stands && !body.only && !body.at && !body.asked) exports.unnamed.push(what);      // the page always says which answer it means
  const answer = stands && answerOf(body.ask), meant = stands && !(body.only && stands.n !== body.only || body.at && answer.at !== body.at);
  if (what === 'answer') return !stands ? null : body.option !== stands.option || body.option === 'own-words' && body.text !== stands.text ? {status: 'other', answer} : {status: 'answered', at: answer.at};
  if (what === 'revert') return !stands ? {status: 'shown'} : meant ? null : {status: 'changed', answer};
  return stands && (body.asked || !meant) ? {status: 'other', answer} : null;
};
exports.unnamed = [];
