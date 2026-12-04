/* Fixed diagnostic parent. Never emit child bytes, regardless of exit status. */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

int main(int argc, char **argv) {
    int fds[2], status;
    if (argc < 2 || pipe(fds) < 0) return 2;
    pid_t pid = fork();
    if (pid < 0) return 2;
    if (!pid) {
        close(fds[0]);
        if (dup2(fds[1], STDERR_FILENO) < 0) _exit(126);
        close(fds[1]);
        int nullfd = open("/dev/null", O_RDWR);
        if (nullfd < 0 || dup2(nullfd, STDOUT_FILENO)<0 || dup2(nullfd, STDIN_FILENO)<0) _exit(126);
        close(nullfd);
        argv[0] = "/bin/codex";
        execv(argv[0], argv);
        _exit(errno == ENOENT ? 127 : 126);
    }
    close(fds[1]);
    char chunk[1024], prefix[8193]={0};
    size_t used=0;
    for (;;) {
        ssize_t n=read(fds[0],chunk,sizeof chunk);
        if (n<0 && errno==EINTR) continue;
        if (n<0) return 2;
        if (!n) break;
        size_t add=(size_t)n;
        if(add>sizeof(prefix)-1-used) add=sizeof(prefix)-1-used;
        memcpy(prefix+used,chunk,add); used+=add;
    }
    close(fds[0]);
    while(waitpid(pid,&status,0)<0) if(errno!=EINTR) return 2;
    const char *category=!used ? "empty" : "unclassified";
    const char *terms[][2]={{"Permission denied","permission_denied"},{"Read-only file system","readonly"},
        {"Operation not permitted","operation_denied"},{"No such file or directory","missing_path"},
        {"Connection refused","connection_refused"},{"MCP startup failed","checker_startup"}};
    for(size_t i=0;i<sizeof terms/sizeof terms[0];i++)
        if(strstr(prefix,terms[i][0])) {category=terms[i][1];break;}
    int rc=WIFEXITED(status)?WEXITSTATUS(status):128+WTERMSIG(status);
    printf("{\"startup_probe\":1,\"exit\":%d,\"stderr_category\":\"%s\"}\n",rc,category);
    return rc;
}
