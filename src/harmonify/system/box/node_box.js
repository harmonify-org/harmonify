// Loaded first into every node of a Windows box (NODE_OPTIONS=--require, box.View.env), for what an AppContainer
// changes under node. A child process's piped stdio: libuv names its pipes \\?\pipe\uv\..., which an AppContainer may
// not create, and retries the refusal forever, so any spawn with piped output never returns (measured: hvigor's
// tools, npm). Pipes under \\.\pipe\LOCAL\ are the box's own: the child gets one end as a file descriptor, the
// caller a stream joined to the other end; spawnSync (execSync, execFileSync) gets files in the box's temp folder.
'use strict';
if (process.platform === 'win32') {
  const cp = require('child_process'), fs = require('fs'), net = require('net'), os = require('os'), path = require('path');
  const { PassThrough } = require('stream');
  let n = 0;
  const own = () => `harmonify-${process.pid}-${++n}`;
  const piped = (s) => s === 'pipe' || s === 'overlapped';

  // Windows' own realpath (GetFinalPathNameByHandle: fs.realpath.native, fs.promises.realpath) turns a path on one
  // of the box's drive letters (HARMONIFY_DRIVES: "Z:<folder>|Y:<folder>") into the folder's own path, on a drive
  // whose root the box can't read: such a path goes back onto its letter
  const drives = (process.env.HARMONIFY_DRIVES || '').split('|').filter(Boolean)
    .map((e) => [e.slice(0, 2), e.slice(2)]).sort((a, b) => b[1].length - a[1].length);
  const onLetter = (p) => {
    if (typeof p !== 'string') return p;
    for (const [d, f] of drives) {
      if (p.slice(0, f.length).toLowerCase() === f.toLowerCase() && (p.length === f.length || p[f.length] === '\\')) {
        return d + (p.slice(f.length) || '\\');
      }
    }
    return p;
  };
  const realSync = fs.realpathSync.native, real = fs.realpath.native, realP = fs.promises.realpath;
  fs.realpathSync.native = (p, o) => onLetter(realSync(p, o));
  fs.realpath.native = (p, o, cb) => {
    if (typeof o === 'function') [o, cb] = [undefined, o];
    real(p, o, (e, r) => cb(e, e ? r : onLetter(r)));
  };
  fs.promises.realpath = async (p, o) => onLetter(await realP(p, o));
  // node's own realpath (its module loading among others) reads each folder from the drive's root, which a box can't
  // read on a drive that isn't one of its letters (EPERM, lstat 'C:\\'): there Windows' realpath answers instead
  const rootRefused = (e) => e && e.code === 'EPERM' && /^[A-Za-z]:\\?$/.test(String(e.path || ''));
  const jsSync = fs.realpathSync, js = fs.realpath;
  fs.realpathSync = Object.assign(function (p, o) {
    try {
      return jsSync(p, o);
    } catch (e) {
      if (!rootRefused(e)) throw e;
      return fs.realpathSync.native(p, o);
    }
  }, { native: fs.realpathSync.native });
  fs.realpath = Object.assign(function (p, o, cb) {
    if (typeof o === 'function') [o, cb] = [undefined, o];
    js(p, o, (e, r) => (rootRefused(e) ? fs.realpath.native(p, o, cb) : cb(e, r)));
  }, { native: fs.realpath.native });

  // spawn, exec, execFile, fork. fork's IPC channel: none (libuv's IPC pipe can't be made either; a child that
  // sends then fails at once instead of hanging). hvigorw forks the build and only waits for its exit
  const spawn = cp.ChildProcess.prototype.spawn;
  cp.ChildProcess.prototype.spawn = function (options) {
    let stdio = options.stdio ?? 'pipe';
    stdio = typeof stdio === 'string' ? (piped(stdio) ? ['pipe', 'pipe', 'pipe'] : stdio) : [...stdio];
    if (!Array.isArray(stdio)) return spawn.call(this, options);
    while (stdio.length < 3) stdio.push(undefined);
    const ours = [];
    try {
      stdio = stdio.map((s, i) => {
        if (s === 'ipc') return 'ignore';
        if (!piped(s) && !(s == null && i < 3)) return s;
        const name = `\\\\.\\pipe\\LOCAL\\${own()}`;
        const server = net.createServer().listen({ path: name, exclusive: true });  // its pipe is made by now
        const stream = new PassThrough();
        server.once('connection', (sock) => {
          server.close();
          if (i === 0) {
            sock.on('error', () => {});  // the child left without reading it all
            stream.pipe(sock);
            stream.on('close', () => sock.end());
          } else {
            sock.on('error', (e) => stream.destroy(e));
            sock.pipe(stream);
            stream.on('close', () => sock.destroy());
          }
        });
        let fd;
        try {
          fd = fs.openSync(name, 'r+');
        } catch (e) {
          server.close();
          throw e;
        }
        ours.push({ i, stream, fd });
        return fd;
      });
      const err = spawn.call(this, { ...options, stdio });
      for (const { i, stream } of ours) {
        this.stdio[i] = stream;
        if (i > 0 && this.pid) {  // 'close' waits for it, as for node's own pipes
          this._closesNeeded++;
          stream.on('close', () => {
            if (++this._closesGot === this._closesNeeded) this.emit('close', this.exitCode, this.signalCode);
          });
        }
      }
      [this.stdin, this.stdout, this.stderr] = [0, 1, 2].map((i) => this.stdio[i] ?? null);
      return err;
    } finally {
      for (const { fd } of ours) fs.closeSync(fd);  // the child holds its own copy; ours would keep EOF away
    }
  };

  // spawnSync, execSync, execFileSync: output to files, input from one. shortcut: no maxBuffer limit on that output
  const sync = process.binding('spawn_sync'), spawnSync = sync.spawn;
  sync.spawn = function (options) {
    const files = [];
    const file = (i, data) => {
      const p = path.join(os.tmpdir(), `${own()}-${i}`);
      if (data != null) fs.writeFileSync(p, data, { flag: 'wx' });
      const fd = fs.openSync(p, data != null ? 'r' : 'wx+');
      files.push({ i, p, fd, out: data == null });
      return { type: 'fd', fd };
    };
    try {
      options.stdio = options.stdio.map((s, i) => !s || !piped(s.type) ? s
        : s.input != null ? file(i, s.input) : s.writable ? file(i) : { type: 'ignore' });
      const result = spawnSync.call(this, options);
      for (const f of files) {
        fs.closeSync(f.fd);
        f.fd = null;
        if (f.out && result.output) result.output[f.i] = fs.readFileSync(f.p);
      }
      return result;
    } finally {
      for (const f of files) {
        if (f.fd !== null) fs.closeSync(f.fd);
        fs.rmSync(f.p, { force: true });
      }
    }
  };
}
