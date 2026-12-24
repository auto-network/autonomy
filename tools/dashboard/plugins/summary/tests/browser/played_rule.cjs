/* What the server says to an answer, a taking back or a dismissal: the rule of asks.py, for the played servers of these tests. One answer stands
 * until it is taken back; the same number gets the first result; and what was meant for another answer is told, with the one that stands. */
'use strict';
exports.make = (stored, answerOf) => (path, body) => {
  const what = path.split('/').pop(); if (!/^(answer|revert|dismiss|good)$/.test(what) || stored().some(x => x.body.n === body.n)) return null;
  const acts = stored().filter(x => x.body.ask === body.ask && /(answer|revert)$/.test(x.path)), last = acts[acts.length - 1], stands = last && last.path.endsWith('answer') ? last.body : null;
  if (what !== 'answer' && what !== 'good' && stands && !body.only && !body.at && !body.asked) exports.unnamed.push(what);      // the page always says which answer it means
  const answer = stands && answerOf(body.ask), meant = stands && !(body.only && stands.n !== body.only || body.at && answer.at !== body.at);
  /* an edited answer names the one it stands instead of; an answer its session is at work on stays, and what they wrote is a message */
  if (what === 'answer' && stands && body.instead) { const it = body.instead; if (it.only && stands.n !== it.only || it.at && answer.at !== it.at) return {status: 'other', answer};
    if (answer.work.state === 'working') return {status: 'message', delivered: true, answer}; return null; }
  if (what === 'answer') return !stands ? null : body.option !== stands.option || body.option === 'own-words' && body.text !== stands.text ? {status: 'other', answer} : {status: 'answered', at: answer.at};
  if (what === 'revert') return !stands ? {status: 'shown'} : meant ? null : {status: 'changed', answer};
  if (what === 'good') return stands ? {status: 'other', answer} : null;
  return stands && (body.asked || !meant) ? {status: 'other', answer} : null;
};
exports.unnamed = [];
