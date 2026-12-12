#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static int check_files(const char *tmp)
{
    char path[1024];
    char data[4] = {0};
    int length = snprintf(path, sizeof(path), "%s/fetch-probe-XXXXXX", tmp);
    if (length < 0 || (size_t)length >= sizeof(path))
        return 0;
    int fd = mkstemp(path);
    if (fd < 0)
        return 0;
    int ok = write(fd, "TS!", 3) == 3 && lseek(fd, 0, SEEK_SET) == 0 &&
             read(fd, data, 3) == 3 && !memcmp(data, "TS!", 3);
    int closed = close(fd);
    int removed = unlink(path);
    return ok && closed == 0 && removed == 0;
}

static int check_process(void)
{
    pid_t pid = fork();
    if (pid < 0)
        return 0;
    if (pid == 0)
        _exit(23);
    int status;
    return waitpid(pid, &status, 0) == pid && WIFEXITED(status) &&
           WEXITSTATUS(status) == 23;
}

static int check_sockets(void)
{
    int pair[2];
    char value = 0;
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, pair) < 0)
        return 0;
    int ok = send(pair[0], "X", 1, 0) == 1 &&
             recv(pair[1], &value, 1, MSG_DONTWAIT) == 1 && value == 'X';
    close(pair[0]);
    close(pair[1]);
    return ok;
}

static int check_ipv4_loopback(void)
{
    int server = socket(AF_INET, SOCK_STREAM, 0);
    if (server < 0)
        return 0;
    int client = -1;
    int peer = -1;
    int ok = 0;
    struct sockaddr_in address = {
        .sin_family = AF_INET,
        .sin_addr.s_addr = htonl(INADDR_LOOPBACK),
    };
    socklen_t length = sizeof(address);
    if (bind(server, (struct sockaddr *)&address, sizeof(address)) == 0 &&
        getsockname(server, (struct sockaddr *)&address, &length) == 0 &&
        listen(server, 1) == 0) {
        client = socket(AF_INET, SOCK_STREAM, 0);
        if (client >= 0 &&
            connect(client, (struct sockaddr *)&address, length) == 0) {
            peer = accept(server, NULL, NULL);
            if (peer >= 0) {
                char value = 0;
                ok = send(client, "X", 1, 0) == 1 &&
                     recv(peer, &value, 1, MSG_DONTWAIT) == 1 && value == 'X';
            }
        }
    }
    if (peer >= 0)
        close(peer);
    if (client >= 0)
        close(client);
    close(server);
    return ok;
}

static void *worker(void *context)
{
    *(int *)context = 42;
    return NULL;
}

static int check_thread(void)
{
    int value = 0;
    pthread_t thread;
    return pthread_create(&thread, NULL, worker, &value) == 0 &&
           pthread_join(thread, NULL) == 0 && value == 42;
}

static int check_clock(void)
{
    struct timespec before, after, delay = {.tv_nsec = 1000000};
    return clock_gettime(CLOCK_MONOTONIC, &before) == 0 &&
           nanosleep(&delay, NULL) == 0 &&
           clock_gettime(CLOCK_MONOTONIC, &after) == 0 &&
           (after.tv_sec > before.tv_sec ||
            (after.tv_sec == before.tv_sec && after.tv_nsec > before.tv_nsec));
}

static int check_memory(void)
{
    unsigned char *memory = calloc(1024, 1);
    if (!memory)
        return 0;
    int zero = memory[1023] == 0;
    memory[1023] = 127;
    int ok = zero && memory[1023] == 127;
    free(memory);
    return ok;
}

int main(int argc, char **argv)
{
#ifdef LOAD_PLUGIN
    if (argc != 3)
        return 2;
#else
    if (argc != 2)
        return 2;
#endif
    if (argv[1][0] != '/')
        return 2;
    if (!check_process() || !check_files(argv[1]) || !check_sockets() ||
        !check_ipv4_loopback() || !check_thread() || !check_clock() || !check_memory()) {
        fputs("JOSHBOX_COMPAT_FAIL\n", stderr);
        return 1;
    }
#ifdef LOAD_PLUGIN
    if (argv[2][0] != '/')
        return 2;
    void *plugin = dlopen(argv[2], RTLD_NOW | RTLD_LOCAL);
    if (!plugin)
        return 1;
    int (*version)(void) = (int (*)(void))dlsym(plugin, "fetch_probe_version");
    int ok = version && version() == 8;
    if (dlclose(plugin) != 0 || !ok)
        return 1;
#endif
    puts("JOSHBOX_COMPAT_OK");
    return 0;
}
