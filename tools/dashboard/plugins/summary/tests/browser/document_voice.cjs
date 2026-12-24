/* The answers read aloud while a document is talked about: a part of document.cjs with a run of its own. Nothing is heard: the page's voice is written down. */
'use strict';
process.env.DOCUMENT_PART = 'voice';
require('./document.cjs');
