"""Run inside Xcode's lldb (`command script import`), never by harmonify's Python: starts the original's background
task on the iPhone. It attaches to the app harmonify started stopped, lets it run, and when the app asks iOS
for a task (`-[BGTaskScheduler submitTaskRequest:error:]`), asks iOS to start `HMFY_TASK` now with the debugger call
Apple gives for this. iOS then runs the app's handler through `-[BGTaskScheduler _runTask:registration:]`. One word
per line on stdout tells hmfy what happened: READY (running: send it to the background), SUBMITTED, RAN, END."""

import os
import time

import lldb

UDID, PID, TASK = os.environ["HMFY_UDID"], os.environ["HMFY_PID"], os.environ["HMFY_TASK"]
WAIT = float(os.environ.get("HMFY_WAIT", "90"))  # s from READY for the app to ask and iOS to run the task
SIMULATE = ('expr -t 30000000 -l objc -- (void)((void (*)(void*, void*, void*))objc_msgSend)('
            '((void* (*)(void*, void*))objc_msgSend)(((void* (*)(const char*))objc_getClass)("BGTaskScheduler"), '
            '((void* (*)(const char*))sel_registerName)("sharedScheduler")), '
            '((void* (*)(const char*))sel_registerName)("_simulateLaunchForTaskWithIdentifier:"), '
            '((void* (*)(void*, void*, const char*))objc_msgSend)(((void* (*)(const char*))objc_getClass)("NSString"), '
            f'((void* (*)(const char*))sel_registerName)("stringWithUTF8String:"), "{TASK}"))')
# The expression runs only where the app stopped in the submit call: stopped anywhere else, lldb can't run code in it

dbg = lldb.debugger
ci = dbg.GetCommandInterpreter()


def run(command: str) -> str:
    r = lldb.SBCommandReturnObject()
    ci.HandleCommand(command, r)
    return (r.GetOutput() or "") + (r.GetError() or "")


def say(word: str) -> None:
    print(f"HMFY {word}", flush=True)


def frames(p: lldb.SBProcess) -> list[str]:
    t = p.GetSelectedThread()
    return [t.GetFrameAtIndex(i).GetFunctionName() or "" for i in range(min(2, t.GetNumFrames()))]


dbg.SetAsync(False)
run(f"device select {UDID}")
run(f"device process attach --pid {PID}")
attached = time.monotonic() + 60  # the attach goes on after the command returns: the app is stopped once it is done
while not ((p := dbg.GetSelectedTarget().GetProcess()).IsValid() and p.GetState() == lldb.eStateStopped):
    if time.monotonic() > attached:
        say("END")
        raise SystemExit
    time.sleep(0.5)
run("breakpoint set -n '-[BGTaskScheduler submitTaskRequest:error:]' -N hmfy")
run("breakpoint set -n '-[BGTaskScheduler _runTask:registration:]' -N hmfy")
dbg.SetAsync(True)
p.Continue()
say("READY")
ran, end = False, time.monotonic() + WAIT
while time.monotonic() < end and p.IsValid() and p.GetState() not in (lldb.eStateExited, lldb.eStateDetached):
    time.sleep(0.5)
    if p.GetState() != lldb.eStateStopped:
        continue
    where = frames(p)
    if any("submitTaskRequest" in f for f in where) and not ran:
        say("SUBMITTED")
        dbg.SetAsync(False)
        run("thread step-out")  # the request is in iOS's hands now
        run(SIMULATE)
        dbg.SetAsync(True)
    elif any("_runTask:registration:" in f for f in where):
        say("RAN")
        ran, end = True, min(end, time.monotonic() + 2)
    p.Continue()
dbg.SetAsync(False)
if p.IsValid() and p.GetState() == lldb.eStateRunning:
    p.Stop()
run("breakpoint delete -f")
run("process detach")  # the app goes on as it was, in the background
say("END")
