/* One reviewed EXPLAIN on our own local connection. Use a disposable lab
 * with matching server headers and an unstripped postgres executable. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <libpq-fe.h>
#include <bpf/bpf.h>
#include <bpf/libbpf.h>
#include "common.h"

#define CHECK(test) do { if (!(test)) { \
    fprintf(stderr, "capture failed at line %d (%s)\n", __LINE__, #test); \
    exit(1); } } while (0)

int
main(int argc, char **argv)
{
    const char *names[] = {PP_NAMES};
    struct bpf_link *links[10];
    struct bpf_object *obj;
    struct bpf_program *prog;
    struct state state;
    struct pp_header header;
    struct row *rows;
    struct stat expected, actual;
    char exe[64];
    char sql[65600] = "EXPLAIN (COSTS OFF) ";
    size_t off = strlen(sql);
    size_t n = fread(sql + off, 1, 65537, stdin);
    unsigned zero = 0;
    int pid, data_fd, rows_fd;
    PGconn *db;
    PGresult *res;

    CHECK(argc == 3 && n && n <= 65536 && !ferror(stdin));
    CHECK(!memchr(sql + off, 0, n));
    db = PQconnectdb("");
    CHECK(PQstatus(db) == CONNECTION_OK && PQhost(db)[0] == '/');
    CHECK(PQserverVersion(db) == PP_PG_VERSION);
    pid = PQbackendPID(db);
    CHECK(pid > 0);
    snprintf(exe, sizeof(exe), "/proc/%d/exe", pid);
    CHECK(!stat(exe, &actual) && !stat(argv[1], &expected));
    CHECK(actual.st_dev == expected.st_dev && actual.st_ino == expected.st_ino);
    res = PQexec(db, "BEGIN READ ONLY; SET LOCAL statement_timeout = '15s'");
    CHECK(PQresultStatus(res) == PGRES_COMMAND_OK);
    PQclear(res);
    obj = bpf_object__open_file(argv[2], NULL);
    CHECK(obj && !bpf_object__load(obj));
    prog = bpf_object__find_program_by_name(obj, "edge");
    data_fd = bpf_object__find_map_fd_by_name(obj, ".bss");
    rows_fd = bpf_object__find_map_fd_by_name(obj, "rows");
    CHECK(prog && data_fd >= 0 && rows_fd >= 0);
    for (unsigned i = 0; i < 10; i++)
    {
        struct bpf_uprobe_opts opts = {
            .sz = sizeof(opts), .func_name = names[i / 2],
            .bpf_cookie = 1 + i / 2 + 8 * (i % 2), .retprobe = i % 2
        };

        links[i] = bpf_program__attach_uprobe_opts(prog, pid, argv[1], 0, &opts);
        CHECK(links[i]);
    }
    res = PQexecParams(db, sql, 0, NULL, NULL, NULL, NULL, 0);
    for (unsigned i = 0; i < 10; i++)
        CHECK(!bpf_link__destroy(links[i]));
    CHECK(PQresultStatus(res) == PGRES_TUPLES_OK);
    PQclear(res);
    PQfinish(db); /* closing the session rolls back the transaction */
    CHECK(!bpf_map_lookup_elem(data_fd, &zero, &state));
    if (state.error)
        fprintf(stderr, "PPBND001 writer error %u\n", state.error);
    CHECK(!state.error && !state.depth && state.completed &&
          state.entered == state.completed && state.used && state.used <= LIMIT);
    rows = calloc(state.used, sizeof(*rows));
    CHECK(rows);
    for (unsigned i = 0; i < state.used; i++)
        CHECK(!bpf_map_lookup_elem(rows_fd, &i, rows + i));
    bpf_object__close(obj);
    header = make_header(&state);
    CHECK(fwrite(&header, sizeof(header), 1, stdout) == 1);
    CHECK(fwrite(rows, sizeof(*rows), state.used, stdout) == state.used);
    CHECK(!fflush(stdout));
    free(rows);
    return 0;
}
