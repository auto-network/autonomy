/* The second half of send_last.cjs: something else is touched while Send waits for the last word. */
'use strict';
process.env.TOUCHED = '1'; require('./send_last.cjs');
