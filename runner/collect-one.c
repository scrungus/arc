/* ARC's stopped-worker collector. Run separately with the snapshot mounted
 * read-only. The operator supplies the sole expected relative source path.
 * stdout contains bytes only after the whole tree and file pass inspection. */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define BYTE_LIMIT 32768

static int reject(const char *reason) {
    fprintf(stderr, "%s\n", reason);
    return 1;
}

int main(int argc, char **argv) {
    if (argc != 3 || strlen(argv[2]) > 255)
        return reject("invalid_policy");
    char path[256];
    strcpy(path, argv[2]);
    int dir = open(argv[1], O_DIRECTORY | O_NOFOLLOW | O_RDONLY);
    if (dir < 0) return reject("missing_root");
    char *remaining = path;
    while (remaining) {
        char *part = strsep(&remaining, "/");
        if (!*part || *part == '.') return reject("invalid_policy");
        DIR *entries = fdopendir(dir);
        if (!entries) return reject("invalid_directory");
        int seen = 0;
        struct dirent *entry;
        errno = 0;
        while ((entry = readdir(entries))) {
            if (!strcmp(entry->d_name, ".") || !strcmp(entry->d_name, "..")) continue;
            if (strcmp(entry->d_name, part) || seen++) return reject("unexpected_path");
        }
        if (errno || seen != 1) return reject("missing_or_unreadable");
        int next = openat(dir, part, O_RDONLY | O_NONBLOCK | O_NOFOLLOW |
                          (remaining ? O_DIRECTORY : 0));
        closedir(entries);
        if (next < 0) return reject("invalid_type");
        dir = next;
    }
    struct stat st;
    if (fstat(dir, &st) || !S_ISREG(st.st_mode) || st.st_nlink != 1 ||
        (st.st_mode & 07111)) return reject("invalid_type_or_mode");
    if (st.st_size < 1 || st.st_size > BYTE_LIMIT) return reject("size");
    unsigned char bytes[BYTE_LIMIT+1];
    size_t used = 0;
    while (used < sizeof(bytes)) {
        ssize_t n = read(dir, bytes+used, sizeof(bytes)-used);
        if (n < 0) return reject("read_failed");
        if (!n) break;
        used += (size_t)n;
    }
    if (used != (size_t)st.st_size || memchr(bytes, 0, used)) return reject("invalid_content");
    return fwrite(bytes, 1, used, stdout) == used && fflush(stdout) == 0 ? 0 : 1;
}
