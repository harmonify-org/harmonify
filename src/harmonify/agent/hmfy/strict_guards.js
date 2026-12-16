// Loaded into hvigor's Node threads by `hmfy build` (NODE_OPTIONS=--require): the compiler's API-version check stops
// counting an enclosing try as handling a newer call, so only a real `if (deviceInfo.sdkApiVersion >= N)` guard does.
// Writes HARMONIFY_GUARD_MARK once patched, so a tools change that moves this code can't silently turn the check off.
'use strict';
const Module = require('module');
const load = Module._load;
Module._load = function () {
  const m = load.apply(this, arguments);
  if (m && typeof m.TryCatchValidator === 'function' && m.TryCatchValidator.prototype && !m.__harmonifyStrict) {
    m.TryCatchValidator.prototype.validate = function () { return false; };
    m.__harmonifyStrict = true;
    if (process.env.HARMONIFY_GUARD_MARK) {
      require('fs').writeFileSync(process.env.HARMONIFY_GUARD_MARK, 'patched\n');
    }
  }
  return m;
};
