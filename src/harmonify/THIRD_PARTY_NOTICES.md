# Third-party notices

harmonify includes material from the projects below, under their licences.

## What the release zips also contain

Each release zip also contains, beside harmonify itself, the programs its installer sets up, unchanged:

- a Python build from python-build-standalone (https://github.com/astral-sh/python-build-standalone), whose licenses
  are in its archive;
- uv (https://github.com/astral-sh/uv), which installs harmonify. Its authors offer it under the MIT License or the
  Apache License 2.0; the zips include it under the Apache License 2.0, whose text is the zip's `LICENSE` file;
- a wheel of each Python package harmonify depends on, each under its own license, included in the wheel.

## Material Design icons

https://github.com/marella/material-design-icons, npm package `@material-design-icons/svg` 0.14.15

harmonify includes this package's archive, unchanged (`harmonify/agent/hmfy/data/`), and copies icons from it into a
migrated app where the original app uses the same icon. The icons are Google's Material Design icons, under the Apache
License 2.0. The archive holds the license's text as `package/LICENSE`.

## Microsoft Execution Containers (MXC)

https://github.com/microsoft/mxc, release v1.0.1

On Windows, harmonify's sandbox for Claude's commands (`harmonify/system/box/mxc.py`) writes the process container
specification in the layout of MXC's `external/windows-sdk/ProcessSecurityEnvironment.fbs` and calls Windows' own
`processmodel.dll` the way MXC's process container backend does. harmonify includes no MXC program or library and runs
none.

```
MIT License

Copyright (c) Microsoft Corporation.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
