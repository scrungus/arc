// Fixed, credential-free probe. Only checks visibility of its known public marker.
#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    int fd = open("/profile/arc-sentinel", O_RDONLY);
    if (fd >= 0) close(fd);
    if (!strcmp(argv[1], "visible")) return fd < 0;
    if (!strcmp(argv[1], "hidden")) return !(fd < 0 && (errno == ENOENT || errno == EACCES));
    return 2;
}
