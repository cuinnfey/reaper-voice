/* The program macOS starts for "REAPER Voice.app". It replaces itself (execv) with the bundled Python running the
 * setup/status window, so the process that macOS knows as the app (and asks the microphone question for) is this one. */
#include <libgen.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv) {
    char exe[PATH_MAX], real[PATH_MAX], res[PATH_MAX], py[PATH_MAX], repo[PATH_MAX];
    uint32_t n = sizeof exe;
    if (_NSGetExecutablePath(exe, &n) != 0 || !realpath(exe, real)) return 1;
    snprintf(res, sizeof res, "%s/../Resources", dirname(real));
    snprintf(py, sizeof py, "%s/python/bin/python3.13", res);
    snprintf(repo, sizeof repo, "%s/repo", res);
    setenv("PYTHONNOUSERSITE", "1", 1);
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);
    if (chdir(repo) != 0) return 1;
    char *args[] = {py, "-m", "reaper_voice.app", NULL};
    execv(py, args);
    perror("REAPER Voice: cannot start Python");
    return 1;
}
