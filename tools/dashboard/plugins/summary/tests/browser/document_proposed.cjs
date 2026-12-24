/* What a session proposes by itself for a document (graph document propose): a part of document.cjs with a run of its own. */
'use strict';
process.env.DOCUMENT_PART = 'proposed';
require('./document.cjs');
