'use strict';
// Loaded into Huawei's DevEco CLI by harmonify (NODE_OPTIONS --require, signing_deveco.py). The tool opens its
// sign-in page with the system's opener: xdg-open, open, or cmd /c start. Its home is not the customer's, so a
// browser it started would not be theirs, and on Windows would end with the tool. The address goes to harmonify
// instead, which opens the page itself: in the opener's place runs a node that sends it and ends with 0, or with 1
// when harmonify can't be reached, as an opener that failed.
const childProcess = require('child_process');

const spawn = childProcess.spawn;
// one line, no double quote: it is one argument of a command line on Windows too
const SEND = "const [port, word] = process.env.HARMONIFY_SIGN_IN_LINK.split(':'); "
  + "const link = require('net').connect(Number(port), '127.0.0.1', "
  + "() => link.end(word + '\\n' + process.argv[1] + '\\n', () => process.exit(0))); "
  + "link.on('error', () => process.exit(1));";

// The address in exactly the tool's three calls (1.3.12), else undefined; for cmd it puts ^ before & | < > ( ) ^ % !
function asked(command, args) {
  if (!Array.isArray(args)) {
    return undefined;
  }
  const url = (command === 'xdg-open' || command === 'open') && args.length === 1 ? args[0]
    : command === 'cmd' && args.length === 4 && args[0] === '/c' && args[1] === 'start' && args[2] === '""'
      ? String(args[3]).replace(/\^(.)/g, '$1') : undefined;
  return typeof url === 'string' && url.startsWith('https://') ? url : undefined;
}

childProcess.spawn = function (command, args, options) {
  const url = asked(command, args);
  if (url === undefined || !process.env.HARMONIFY_SIGN_IN_LINK) {
    return spawn.apply(this, arguments);
  }
  return spawn.call(this, process.execPath, ['-e', SEND, url], options);
};
require('module').syncBuiltinESMExports(); // the tool imports spawn by name
