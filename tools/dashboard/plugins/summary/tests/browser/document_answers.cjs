/* Who answers when a document is talked about: the second part of document.cjs, a run of its own because one run may take two minutes at most. */
'use strict';
process.env.DOCUMENT_PART = 'answers';
require('./document.cjs');
