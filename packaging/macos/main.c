/* HubTrack.app's program: runs the bundled Python inside this process, so the Dock, the menu bar and
   Activity Monitor show HubTrack. Nothing outside the app is imported. */
#include <Python.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdlib.h>
#include <string.h>

static const char boot[] =
    "import os, sys\n"
    "sys.path.insert(0, os.path.join(os.path.dirname(sys.prefix), 'app'))\n"
    "from hubtrack.__main__ import main\n"
    "sys.argv = ['hubtrack', *(sys.argv[1:] or ['desktop'])]\n"
    "sys.exit(main())\n";

static void check(PyStatus status) {
    if (PyStatus_Exception(status)) Py_ExitStatusException(status);
}

int main(int argc, char **argv) {
    char raw[PATH_MAX], path[PATH_MAX], home[PATH_MAX];
    uint32_t size = sizeof raw;
    if (_NSGetExecutablePath(raw, &size) || !realpath(raw, path)) return 2;
    for (int i = 0; i < 2; i++) *strrchr(path, '/') = 0; /* .../Contents */
    if (snprintf(home, sizeof home, "%s/Resources/python", path) >= (int)sizeof home) return 2;

    PyPreConfig before;
    PyPreConfig_InitIsolatedConfig(&before);
    before.utf8_mode = 1; /* the Finder sets no locale, which would mean ASCII */
    check(Py_PreInitialize(&before));

    PyConfig config;
    PyConfig_InitIsolatedConfig(&config);
    config.parse_argv = 0;
    config.write_bytecode = 0; /* writing inside the app would break its signature */
    config.install_signal_handlers = 1;
    check(PyConfig_SetBytesString(&config, &config.home, home));
    check(PyConfig_SetBytesArgv(&config, argc, argv));
    check(Py_InitializeFromConfig(&config));
    PyConfig_Clear(&config);
    int failed = PyRun_SimpleString(boot);
    return Py_FinalizeEx() < 0 || failed;
}
