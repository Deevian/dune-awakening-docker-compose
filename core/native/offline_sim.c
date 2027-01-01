/*
 * offline_sim.so - the game's single-player offline base simulation on
 * dedicated map servers, loaded into DuneSandboxServer with LD_PRELOAD.
 *
 * When a base finishes loading, the game asks its database backend for the
 * base's "last fuel update" data - (found, game clock, unix seconds) - and, if
 * found, runs the base forward for the time nobody simulated it: generator
 * fuel, windtrap water and crafting queues (decay does not advance). It saves
 * that data whenever a base's fuel state changes. On dedicated servers none of
 * it happens: three places return early for NM_DedicatedServer, and the
 * Postgres backend's GetLastFuelUpdateData / SetLastFuelUpdateData are empty
 * stubs (single-player keeps the data in SQLite).
 *
 * This library, following a plan written by offline_sim_plan.py for the exact
 * game build (every location is found there by meaning and verified here byte
 * for byte; any mismatch and nothing is changed):
 *   - removes the three dedicated-server jumps, in memory only;
 *   - replaces the Set stub's vtable entry: values go to a queue that a
 *     background thread upserts into ptero_addons.offline_sim;
 *   - replaces the Get stub's vtable entry: it records which base each
 *     returned task is for (the stub's own answer, "found" with zero
 *     timestamps, would simulate ~56 years);
 *   - hooks the load callback right before it checks the finished task for an
 *     error (the stub fails with "not implemented"): a trampoline replays the
 *     8 bytes there, then, for a base with saved data, disposes of the error
 *     the way the game does and fills in the real answer; otherwise "not
 *     found", and the game skips the base as before.
 *
 * Environment: DUNE_OFFLINE_SIM_PLAN (plan file), DUNE_OFFLINE_SIM_PG (libpq
 * conninfo). Database access uses the libpq the game itself links and exports
 * (see load_pq); nothing happens outside the game process, so the shell
 * wrapper that LD_PRELOAD also reaches is untouched.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <link.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#define GAME_EXE "DuneSandboxServer-Linux-Shipping"
#define MAX_PATCHES 16
#define MAX_HOOKS 4
#define MAX_PATCH_LEN 16
#ifndef OFFLINE_SIM_FIRST_CONNECT_DELAY
#define OFFLINE_SIM_FIRST_CONNECT_DELAY 10
#endif

/* ---- logging ------------------------------------------------------------ */
static void say(const char *fmt, ...) {
    char buf[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    char ts[32];
    time_t now = time(NULL);
    struct tm tmv;
    strftime(ts, sizeof ts, "%Y-%m-%d %H:%M:%S", gmtime_r(&now, &tmv));
    fprintf(stderr, "[offline-sim] %s UTC pid %d: %s\n", ts, (int)getpid(), buf);
    fflush(stderr);
}

/* ---- plan ----------------------------------------------------------------- */
struct patch { uintptr_t va; size_t len; unsigned char orig[MAX_PATCH_LEN], repl[MAX_PATCH_LEN]; };
struct hook { uintptr_t va; unsigned char bytes[16]; size_t len; int task_reg; };
static struct {
    char vtable[128];
    uintptr_t get_slot, get_fn, set_slot, set_fn;
    uintptr_t r_found, r_a, r_b;
    struct hook hooks[MAX_HOOKS]; int nhooks;
    uintptr_t err_slot, err_extra;
    struct patch patches[MAX_PATCHES]; int npatches;
    int have_get, have_set, have_result, have_error;
} plan;

static int unhex(const char *s, unsigned char *out, size_t max, size_t *len) {
    size_t n = strlen(s);
    if (n % 2 || n / 2 > max) return -1;
    for (size_t i = 0; i < n / 2; i++) {
        unsigned v;
        if (sscanf(s + 2 * i, "%2x", &v) != 1) return -1;
        out[i] = (unsigned char)v;
    }
    *len = n / 2;
    return 0;
}

static int read_plan(const char *path) {
    FILE *f = fopen(path, "r");
    if (!f) { say("no plan at %s (%s): off", path, strerror(errno)); return -1; }
    char line[512];
    while (fgets(line, sizeof line, f)) {
        line[strcspn(line, "\r\n")] = 0;
        if (!line[0] || line[0] == '#') continue;
        char *eq = strchr(line, '=');
        if (!eq) continue;
        *eq = 0;
        const char *k = line, *v = eq + 1;
        if (!strcmp(k, "vtable")) {
            snprintf(plan.vtable, sizeof plan.vtable, "%s", v);
        } else if (!strcmp(k, "get")) {
            plan.have_get = sscanf(v, "%li:%li", (long *)&plan.get_slot, (long *)&plan.get_fn) == 2;
        } else if (!strcmp(k, "set")) {
            plan.have_set = sscanf(v, "%li:%li", (long *)&plan.set_slot, (long *)&plan.set_fn) == 2;
        } else if (!strcmp(k, "result")) {
            plan.have_result = sscanf(v, "%li:%li:%li", (long *)&plan.r_found, (long *)&plan.r_a, (long *)&plan.r_b) == 3;
        } else if (!strcmp(k, "hook")) {
            char hx[40]; size_t n;
            struct hook *h = &plan.hooks[plan.nhooks];
            if (plan.nhooks < MAX_HOOKS &&
                sscanf(v, "%li:%39[0-9a-f]:%d", (long *)&h->va, hx, &h->task_reg) == 3 &&
                !unhex(hx, h->bytes, sizeof h->bytes, &n) && n >= 5 && h->task_reg >= 0 && h->task_reg < 16) {
                h->len = n;
                plan.nhooks++;
            }
        } else if (!strcmp(k, "error")) {
            plan.have_error = sscanf(v, "%li:%li", (long *)&plan.err_slot, (long *)&plan.err_extra) == 2;
        } else if (!strcmp(k, "patch") && plan.npatches < MAX_PATCHES) {
            struct patch *p = &plan.patches[plan.npatches];
            char o[64], r[64]; size_t lo, lr;
            if (sscanf(v, "%li:%63[0-9a-f]:%63[0-9a-f]", (long *)&p->va, o, r) == 3 &&
                !unhex(o, p->orig, MAX_PATCH_LEN, &lo) && !unhex(r, p->repl, MAX_PATCH_LEN, &lr) && lo == lr && lo) {
                p->len = lo;
                plan.npatches++;
            }
        }
    }
    fclose(f);
    if (!plan.vtable[0] || !plan.have_get || !plan.have_set || !plan.have_result || !plan.nhooks || !plan.have_error || !plan.npatches) {
        say("plan %s is incomplete: off", path);
        return -1;
    }
    return 0;
}

/* ---- memory ------------------------------------------------------------- */
static uintptr_t bias;

static int first_object(struct dl_phdr_info *info, size_t size, void *data) {
    (void)size; (void)data;
    bias = info->dlpi_addr;  /* the main executable comes first */
    return 1;
}

static int set_prot(void *addr, size_t len, int prot) {
    long pg = sysconf(_SC_PAGESIZE);
    uintptr_t start = (uintptr_t)addr & ~(uintptr_t)(pg - 1);
    uintptr_t end = ((uintptr_t)addr + len + pg - 1) & ~(uintptr_t)(pg - 1);
    return mprotect((void *)start, end - start, prot);
}

static int write_code(uintptr_t at, const void *bytes, size_t len) {
    if (set_prot((void *)at, len, PROT_READ | PROT_WRITE | PROT_EXEC)) return -1;
    memcpy((void *)at, bytes, len);
    __builtin___clear_cache((char *)at, (char *)at + len);
    return set_prot((void *)at, len, PROT_READ | PROT_EXEC);
}

static void *alloc_near(uintptr_t target, size_t len) {
    long pg = sysconf(_SC_PAGESIZE);
    for (long step = 1; step < 0x1C00; step++) {  /* 256 KiB steps, up to ~1.75 GiB away, below then above */
        for (int dir = -1; dir <= 1; dir += 2) {
            uintptr_t hint = (target & ~(uintptr_t)(pg - 1)) + (uintptr_t)(dir * step * 0x40000L);
            void *p = mmap((void *)hint, len, PROT_READ | PROT_WRITE | PROT_EXEC,
                           MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
            if (p == MAP_FAILED) continue;
            intptr_t d = (intptr_t)p - (intptr_t)target;
            if (d > -0x70000000L && d < 0x70000000L) return p;
            munmap(p, len);
        }
    }
    return NULL;
}

/* ---- libpq (the game's own) ------------------------------------------------ */
typedef struct pg_conn PGconn;
typedef struct pg_result PGresult;
static struct {
    PGconn *(*connectdb)(const char *);
    int (*status)(const PGconn *);
    void (*finish)(PGconn *);
    char *(*errmsg)(const PGconn *);
    PGresult *(*exec)(PGconn *, const char *);
    PGresult *(*execParams)(PGconn *, const char *, int, const void *, const char *const *,
                            const int *, const int *, int);
    int (*resultStatus)(const PGresult *);
    int (*ntuples)(const PGresult *);
    char *(*getvalue)(const PGresult *, int, int);
    void (*clear)(PGresult *);
} pq;
#define PGRES_COMMAND_OK 1
#define PGRES_TUPLES_OK 2
#define CONNECTION_OK 0
static const char *libpq_name = "libpq";

/* The game links its own libpq (and OpenSSL) statically and exports them: use
 * that copy. Loading the system libpq next to it crashes the server - its
 * internal calls bind to the game's copies of libpq/OpenSSL, a different
 * version. The system libpq is only for the test harness, outside the game. */
static int load_pq(void) {
    void *h = RTLD_DEFAULT;
    const char *which = "the game's own libpq";
    if (!dlsym(h, "PQconnectdb")) {
        h = dlopen("libpq.so.5", RTLD_NOW | RTLD_LOCAL);
        which = "libpq.so.5";
        if (!h) { say("no libpq (%s): off", dlerror()); return -1; }
    }
#define SYM(field, name) if (!(*(void **)&pq.field = dlsym(h, name))) { say("%s lacks %s: off", which, name); return -1; }
    SYM(connectdb, "PQconnectdb") SYM(status, "PQstatus") SYM(finish, "PQfinish") SYM(errmsg, "PQerrorMessage")
    SYM(exec, "PQexec") SYM(execParams, "PQexecParams") SYM(resultStatus, "PQresultStatus")
    SYM(ntuples, "PQntuples") SYM(getvalue, "PQgetvalue") SYM(clear, "PQclear")
#undef SYM
    libpq_name = which;
    return 0;
}

static const char *conninfo;
/* One implicit transaction; the advisory lock makes map servers starting at the
 * same moment take turns (concurrent CREATE ... IF NOT EXISTS can fail with a
 * duplicate key in pg_type). */
static const char *SCHEMA_SQL =
    "SET client_min_messages = warning;"
    "SELECT pg_advisory_xact_lock(7311001);"
    "CREATE SCHEMA IF NOT EXISTS ptero_addons;"
    "CREATE TABLE IF NOT EXISTS ptero_addons.offline_sim ("
    " actor_id bigint PRIMARY KEY, game_time bigint NOT NULL, unix_time bigint NOT NULL,"
    " updated_at timestamptz NOT NULL DEFAULT now())";

/* Connect (or reconnect) *c; 0 when usable. */
static int pg_ready(PGconn **c, int *warned) {
    if (*c && pq.status(*c) == CONNECTION_OK) return 0;
    if (*c) { pq.finish(*c); *c = NULL; }
    *c = pq.connectdb(conninfo);
    if (!*c || pq.status(*c) != CONNECTION_OK) {
        if (!*warned) say("database connection failed: %s", *c ? pq.errmsg(*c) : "out of memory");
        *warned = 1;
        if (*c) { pq.finish(*c); *c = NULL; }
        return -1;
    }
    PGresult *r = pq.exec(*c, SCHEMA_SQL);
    int ok = r && pq.resultStatus(r) == PGRES_COMMAND_OK;
    if (r) pq.clear(r);
    if (!ok) { say("could not create ptero_addons.offline_sim: %s", pq.errmsg(*c)); return -1; }
    *warned = 0;
    return 0;
}

/* ---- saved values: pending queue + reads -------------------------------- */
struct rec { int64_t id, a, b; };
#define QCAP 4096
static struct rec queue[QCAP];
static int qlen;
static pthread_mutex_t qlock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t qcond = PTHREAD_COND_INITIALIZER;

static void enqueue(int64_t id, int64_t a, int64_t b) {
    pthread_mutex_lock(&qlock);
    int i;
    for (i = 0; i < qlen && queue[i].id != id; i++) ;
    if (i < qlen || qlen < QCAP) {
        queue[i] = (struct rec){id, a, b};
        if (i == qlen) qlen++;
    }
    pthread_cond_signal(&qcond);
    pthread_mutex_unlock(&qlock);
}

static int pending(int64_t id, int64_t *a, int64_t *b) {
    int hit = 0;
    pthread_mutex_lock(&qlock);
    for (int i = 0; i < qlen; i++)
        if (queue[i].id == id) { *a = queue[i].a; *b = queue[i].b; hit = 1; break; }
    pthread_mutex_unlock(&qlock);
    return hit;
}

static PGconn *wconn;
static int wwarned;
static void flush_batch(PGconn **conn, int *warned, struct rec *batch, int n) {
    if (!n || pg_ready(conn, warned)) return;
    char *sql = malloc((size_t)n * 64 + 256);
    if (!sql) return;
    size_t o = (size_t)sprintf(sql, "INSERT INTO ptero_addons.offline_sim (actor_id, game_time, unix_time) VALUES ");
    for (int i = 0; i < n; i++)
        o += (size_t)sprintf(sql + o, "%s(%lld,%lld,%lld)", i ? "," : "",
                             (long long)batch[i].id, (long long)batch[i].a, (long long)batch[i].b);
    sprintf(sql + o, " ON CONFLICT (actor_id) DO UPDATE SET game_time = EXCLUDED.game_time,"
                     " unix_time = EXCLUDED.unix_time, updated_at = now()");
    PGresult *r = pq.exec(*conn, sql);
    if (!r || pq.resultStatus(r) != PGRES_COMMAND_OK) say("saving %d base(s) failed: %s", n, pq.errmsg(*conn));
    if (r) pq.clear(r);
    free(sql);
}

static void *writer(void *arg) {
    (void)arg;
    static struct rec batch[QCAP];
    /* connect (and create the table) early, so a problem shows at start - but not
     * while the game is still running its own static initialisation */
    sleep(OFFLINE_SIM_FIRST_CONNECT_DELAY);
    if (!pg_ready(&wconn, &wwarned)) say("connected with %s; ptero_addons.offline_sim ready", libpq_name);
    for (;;) {
        pthread_mutex_lock(&qlock);
        while (!qlen) pthread_cond_wait(&qcond, &qlock);
        pthread_mutex_unlock(&qlock);
        sleep(2);  /* coalesce bursts */
        pthread_mutex_lock(&qlock);
        int n = qlen;
        memcpy(batch, queue, (size_t)n * sizeof *batch);
        pthread_mutex_unlock(&qlock);
        flush_batch(&wconn, &wwarned, batch, n);
        /* drop what was written, keep anything newer queued meanwhile */
        pthread_mutex_lock(&qlock);
        int k = 0;
        for (int i = 0; i < qlen; i++) {
            int same = 0;
            for (int j = 0; j < n; j++)
                if (queue[i].id == batch[j].id && queue[i].a == batch[j].a && queue[i].b == batch[j].b) { same = 1; break; }
            if (!same) queue[k++] = queue[i];
        }
        qlen = k;
        pthread_mutex_unlock(&qlock);
    }
    return NULL;
}

/* Write whatever is queued right now, on its own connection (used at exit). */
static void flush_now(void) {
    static struct rec batch[QCAP];
    pthread_mutex_lock(&qlock);
    int n = qlen;
    memcpy(batch, queue, (size_t)n * sizeof *batch);
    qlen = 0;
    pthread_mutex_unlock(&qlock);
    PGconn *c = NULL;
    int w = 0;
    flush_batch(&c, &w, batch, n);
    if (c) pq.finish(c);
}

static PGconn *rconn;
static int rwarned;
static pthread_mutex_t rlock = PTHREAD_MUTEX_INITIALIZER;
static int lookup(int64_t id, int64_t *a, int64_t *b) {
    if (pending(id, a, b)) return 1;
    int found = 0;
    pthread_mutex_lock(&rlock);
    if (!pg_ready(&rconn, &rwarned)) {
        char ids[32];
        snprintf(ids, sizeof ids, "%lld", (long long)id);
        const char *params[1] = {ids};
        PGresult *r = pq.execParams(rconn, "SELECT game_time, unix_time FROM ptero_addons.offline_sim WHERE actor_id = $1",
                                    1, NULL, params, NULL, NULL, 0);
        if (r && pq.resultStatus(r) == PGRES_TUPLES_OK) {
            if (pq.ntuples(r) == 1) {
                *a = strtoll(pq.getvalue(r, 0, 0), NULL, 10);
                *b = strtoll(pq.getvalue(r, 0, 1), NULL, 10);
                found = 1;
            }
        } else {
            say("reading base %lld failed: %s", (long long)id, pq.errmsg(rconn));
        }
        if (r) pq.clear(r);
    }
    pthread_mutex_unlock(&rlock);
    return found;
}

/* ---- task -> base id, between Get and the load callback -------------------- */
#define TCAP 1024
static struct { void *task; int64_t id; } tasks[TCAP];
static pthread_mutex_t tlock = PTHREAD_MUTEX_INITIALIZER;

static void remember(void *task, int64_t id) {
    pthread_mutex_lock(&tlock);
    size_t h = ((uintptr_t)task >> 4) % TCAP, free_at = TCAP;
    for (size_t i = 0; i < TCAP; i++) {
        size_t j = (h + i) % TCAP;
        if (tasks[j].task == task) { free_at = j; break; }
        if (!tasks[j].task && free_at == TCAP) free_at = j;
    }
    if (free_at == TCAP) free_at = h;  /* full: overwrite (that base just gets "not found") */
    tasks[free_at].task = task;
    tasks[free_at].id = id;
    pthread_mutex_unlock(&tlock);
}

static int take(void *task, int64_t *id) {
    int hit = 0;
    pthread_mutex_lock(&tlock);
    size_t h = ((uintptr_t)task >> 4) % TCAP;
    for (size_t i = 0; i < TCAP; i++) {
        size_t j = (h + i) % TCAP;
        if (tasks[j].task == task) { *id = tasks[j].id; tasks[j].task = NULL; hit = 1; break; }
    }
    pthread_mutex_unlock(&tlock);
    return hit;
}

/* ---- the hooks ------------------------------------------------------------ */
typedef void *(*get_fn_t)(void *ret, void *self, int64_t id);
typedef void *(*set_fn_t)(void *ret, void *self, int64_t id, int64_t game_time, int64_t unix_time);
static get_fn_t orig_get;
static set_fn_t orig_set;
static long n_found, n_missing, n_saved;

/* ---- "simulated up to now": periodic and at shutdown ------------------------
 * The game only saves a base's (game clock, unix time) when its power setup
 * changes, so a catch-up after a restart would also count the time the map ran
 * live since then. Every base this map server has loaded or saved is therefore
 * stamped "simulated up to now" every REFRESH seconds and when the process exits.
 * The game clock is global to the map: the newest pair the game itself handed
 * to Set is the reference, advanced 1:1 with real time. */
#define KCAP 8192
static int64_t known_ids[KCAP];
static int nknown;
static int64_t ref_game, ref_unix;
static int have_ref;
static pthread_mutex_t klock = PTHREAD_MUTEX_INITIALIZER;

static void note_base(int64_t id) {
    pthread_mutex_lock(&klock);
    int i;
    for (i = 0; i < nknown && known_ids[i] != id; i++) ;
    if (i == nknown && nknown < KCAP) known_ids[nknown++] = id;
    pthread_mutex_unlock(&klock);
}

static void note_clock(int64_t game_time, int64_t unix_time) {
    pthread_mutex_lock(&klock);
    if (have_ref && unix_time - ref_unix >= 120) {
        double rate = (double)(game_time - ref_game) / (double)(unix_time - ref_unix);
        if (rate < 0.95 || rate > 1.05)
            say("the game clock moved %.2f s per real second over the last %lld s (expected 1.00)",
                rate, (long long)(unix_time - ref_unix));
    }
    if (!have_ref) say("game clock reference: %lld at %lld", (long long)game_time, (long long)unix_time);
    ref_game = game_time;
    ref_unix = unix_time;
    have_ref = 1;
    pthread_mutex_unlock(&klock);
}

/* The game clock is universe time, kept by the servers in farm_variables:
 * seconds since universe_time_timestamp minus the banked downtime (microseconds).
 * Returns 1 and the clock now, or 0 when the database does not answer. */
static PGconn *cconn;
static int cwarned;
static pthread_mutex_t clock_lock = PTHREAD_MUTEX_INITIALIZER;
static int db_game_clock(int64_t *game_now, int64_t *unix_now) {
    int ok = 0;
    pthread_mutex_lock(&clock_lock);
    if (!pg_ready(&cconn, &cwarned)) {
        PGresult *r = pq.exec(cconn,
            "SELECT round(extract(epoch from ((now() at time zone 'UTC') - universe_time_timestamp))"
            " - down_time_accumulation / 1e6)::bigint, extract(epoch from now())::bigint FROM farm_variables");
        if (r && pq.resultStatus(r) == PGRES_TUPLES_OK && pq.ntuples(r) == 1) {
            *game_now = strtoll(pq.getvalue(r, 0, 0), NULL, 10);
            *unix_now = strtoll(pq.getvalue(r, 0, 1), NULL, 10);
            ok = *game_now > 0;
        } else if (!cwarned) {
            say("reading the game clock from farm_variables failed: %s", pq.errmsg(cconn));
            cwarned = 1;
        }
        if (r) pq.clear(r);
    }
    pthread_mutex_unlock(&clock_lock);
    return ok;
}

/* Queue "simulated up to now" for every known base; returns how many. */
static int refresh_all(const char *why) {
    int64_t db_game = 0, db_unix = 0;
    int from_db = db_game_clock(&db_game, &db_unix);
    pthread_mutex_lock(&klock);
    if (!from_db && !have_ref) {
        pthread_mutex_unlock(&klock);
        if (nknown) say("%s: no game clock (database unreachable, no save since start); not stamping", why);
        return 0;
    }
    int64_t now = (int64_t)time(NULL), game_now;
    if (from_db) {
        game_now = db_game + (now - db_unix);
        if (have_ref) {
            int64_t from_save = ref_game + (now - ref_unix);
            if (llabs(from_save - game_now) > 30)
                say("game clock: %lld from the database, %lld from the last save; using the database", (long long)game_now, (long long)from_save);
        }
    } else {
        game_now = ref_game + (now - ref_unix);
    }
    int n = nknown;
    static int64_t ids[KCAP];
    memcpy(ids, known_ids, (size_t)n * sizeof *ids);
    pthread_mutex_unlock(&klock);
    for (int i = 0; i < n; i++) enqueue(ids[i], game_now, now);
    if (n) say("%s: %d base(s) marked simulated up to now (game clock %lld, %s)", why, n, (long long)game_now,
               from_db ? "from the database" : "from the last save");
    return n;
}

static int refresh_secs = 300;
static void *refresher(void *arg) {
    (void)arg;
    for (;;) {
        sleep((unsigned)refresh_secs);
        refresh_all("every 5 min");
    }
    return NULL;
}

static int active;
static void flush_now(void);
__attribute__((destructor)) static void offline_sim_fini(void) {
    if (!active) return;
    if (refresh_all("shutdown")) flush_now();
}

static void *my_get(void *ret, void *self, int64_t id) {
    void *r = orig_get(ret, self, id);
    char *task = *(char **)ret;
    if (task) remember(task, id);
    note_base(id);
    say("base %lld: the game asked for its saved data (task %s, stub %s)", (long long)id,
        task ? (*(void **)task ? "pending" : "finished") : "missing",
        task && *(void **)(task + plan.err_slot) ? "failed as expected" : "did not fail");
    return r;
}

static void *my_set(void *ret, void *self, int64_t id, int64_t game_time, int64_t unix_time) {
    if (unix_time > 0) {
        enqueue(id, game_time, unix_time);
        note_base(id);
        int64_t now = (int64_t)time(NULL);
        if (unix_time <= now + 300 && unix_time > now - 86400 && game_time >= 0)
            note_clock(game_time, unix_time);  /* only a plausible, current pair is a reference */
    }
    if (++n_saved == 1) say("first base saved (id %lld); saving goes to ptero_addons.offline_sim", (long long)id);
    return orig_set(ret, self, id, game_time, unix_time);
}

/* The Pgsql stub fails with "not implemented"; dispose of that error exactly the way
 * the game's own error check does (clear the slot, call the error's virtual
 * slot 1 - its deleting destructor - and zero the companion field). */
static void clear_error(char *task) {
    void **slot = (void **)(task + plan.err_slot);
    void *err = *slot;
    if (err) {
        *slot = NULL;
        void (**vt)(void *) = *(void (***)(void *))err;
        vt[1](err);
    }
    *(void **)(task + plan.err_extra) = NULL;
}

/* Called by the trampoline with the finished fetch task, right before the game
 * checks it for an error and reads the result. */
void offline_sim_fill(char *task) {
    int64_t id = 0, a = 0, b = 0;
    int known = take(task, &id);
    int found = known && lookup(id, &a, &b);
    int64_t now = (int64_t)time(NULL);
    if (found && (b <= 0 || b > now + 300 || a < 0)) {
        say("base %lld: saved data looks wrong (game %lld, unix %lld); not simulating it", (long long)id, (long long)a, (long long)b);
        found = 0;
    }
    if (found) {
        clear_error(task);
        task[plan.r_found] = 1;
        *(int64_t *)(task + plan.r_a) = a;
        *(int64_t *)(task + plan.r_b) = b;
        n_found++;
        say("base %lld: catching up %lld s since its fuel was last updated", (long long)id, (long long)(now - b));
        return;
    }
    /* no data: "not found" (and the stub's error stays, so the game skips it as before) */
    task[plan.r_found] = 0;
    *(int64_t *)(task + plan.r_a) = 0;
    *(int64_t *)(task + plan.r_b) = 0;
    n_missing++;
    if (!known) say("a base loaded through an unknown fetch; not simulating it");
    else say("base %lld: no saved data yet (saved when fuel is added or a building placed); not simulating it", (long long)id);
}

/* trampoline: replay the original bytes (they load the task register), save the
 * caller-saved registers, call offline_sim_fill(task), restore, jump back. */
static int build_trampoline(unsigned char *t, const struct hook *h, uintptr_t back) {
    unsigned char *p = t;
    memcpy(p, h->bytes, h->len); p += h->len;
    static const unsigned char save[] = {
        0x48, 0x8d, 0x64, 0x24, 0x80,  /* lea rsp, [rsp-0x80]: step over the red zone */
        0x55,                   /* push rbp */
        0x48, 0x89, 0xe5,       /* mov rbp, rsp */
        0x50, 0x51, 0x52, 0x56, 0x57,       /* push rax rcx rdx rsi rdi */
        0x41, 0x50, 0x41, 0x51, 0x41, 0x52, 0x41, 0x53,  /* push r8-r11 */
        0x48, 0x83, 0xe4, 0xf0, /* and rsp, -16 */
    };
    memcpy(p, save, sizeof save); p += sizeof save;
    /* mov rdi, <task reg> : REX.W (+B) 89 /r, modrm 11 reg rdi */
    *p++ = (unsigned char)(0x48 | (h->task_reg >= 8 ? 4 : 0));
    *p++ = 0x89;
    *p++ = (unsigned char)(0xC0 | ((h->task_reg & 7) << 3) | 7);
    /* movabs rax, offline_sim_fill ; call rax */
    *p++ = 0x48; *p++ = 0xB8;
    uintptr_t fn = (uintptr_t)&offline_sim_fill;
    memcpy(p, &fn, 8); p += 8;
    *p++ = 0xFF; *p++ = 0xD0;
    static const unsigned char restore[] = {
        0x48, 0x8d, 0x65, 0xb8, /* lea rsp, [rbp-0x48] */
        0x41, 0x5b, 0x41, 0x5a, 0x41, 0x59, 0x41, 0x58,  /* pop r11-r8 */
        0x5f, 0x5e, 0x5a, 0x59, 0x58,       /* pop rdi rsi rdx rcx rax */
        0x5d,                   /* pop rbp */
        0x48, 0x8d, 0xa4, 0x24, 0x80, 0x00, 0x00, 0x00,  /* lea rsp, [rsp+0x80] */
    };
    memcpy(p, restore, sizeof restore); p += sizeof restore;
    /* jmp rel32 back */
    *p++ = 0xE9;
    intptr_t rel = (intptr_t)back - (intptr_t)(p + 4);
    if (rel < INT32_MIN || rel > INT32_MAX) return -1;
    int32_t r32 = (int32_t)rel;
    memcpy(p, &r32, 4); p += 4;
    return (int)(p - t);
}

/* Jump from `at` (the h->len bytes there) to a trampoline near it; 0 on success. */
static int install_hook(uintptr_t at, const struct hook *h) {
    unsigned char *tramp = alloc_near(at, 4096);
    if (!tramp) { say("no memory near the game code for the trampoline"); return -1; }
    if (build_trampoline(tramp, h, at + h->len) < 0 || set_prot(tramp, 4096, PROT_READ | PROT_EXEC)) {
        munmap(tramp, 4096);
        return -1;
    }
    unsigned char jmp[16];
    memset(jmp, 0x90, sizeof jmp);  /* NOPs after the jmp are never executed */
    jmp[0] = 0xE9;
    int32_t rel = (int32_t)((intptr_t)tramp - (intptr_t)(at + 5));
    memcpy(jmp + 1, &rel, 4);
    return write_code(at, jmp, h->len);
}

/* ---- setup ----------------------------------------------------------------- */
static int is_game(void) {
    char buf[4096];
    ssize_t n = readlink("/proc/self/exe", buf, sizeof buf - 1);
    if (n <= 0) return 0;
    buf[n] = 0;
    const char *base = strrchr(buf, '/');
    return base && !strcmp(base + 1, GAME_EXE);
}

__attribute__((constructor)) static void offline_sim_init(void) {
    if (!is_game()) return;
    const char *path = getenv("DUNE_OFFLINE_SIM_PLAN");
    conninfo = getenv("DUNE_OFFLINE_SIM_PG");
    if (!path || !conninfo) { say("DUNE_OFFLINE_SIM_PLAN/DUNE_OFFLINE_SIM_PG not set: off"); return; }
    if (read_plan(path) || load_pq()) return;
    dl_iterate_phdr(first_object, NULL);

    /* verify everything before changing anything */
    for (int i = 0; i < plan.npatches; i++) {
        struct patch *p = &plan.patches[i];
        if (memcmp((void *)(bias + p->va), p->orig, p->len) && memcmp((void *)(bias + p->va), p->repl, p->len)) {
            say("gate %d at %#lx is not the expected code: off", i, (unsigned long)p->va);
            return;
        }
    }
    for (int i = 0; i < plan.nhooks; i++)
        if (memcmp((void *)(bias + plan.hooks[i].va), plan.hooks[i].bytes, plan.hooks[i].len)) {
            say("fetch result read at %#lx is not the expected code: off", (unsigned long)plan.hooks[i].va);
            return;
        }
    char *vt = dlsym(RTLD_DEFAULT, plan.vtable);
    if (!vt) { say("%s not found: off", plan.vtable); return; }
    void **slots = (void **)(vt + 0x10);
    void **gslot = (void **)((char *)slots + plan.get_slot), **sslot = (void **)((char *)slots + plan.set_slot);
    if ((uintptr_t)*gslot != bias + plan.get_fn || (uintptr_t)*sslot != bias + plan.set_fn) {
        say("totem database vtable is not the expected layout: off");
        return;
    }
    pthread_t th;
    if (pthread_create(&th, NULL, writer, NULL)) { say("could not start the writer thread: off"); return; }
    pthread_detach(th);
    const char *rs = getenv("DUNE_OFFLINE_SIM_REFRESH");
    if (rs && atoi(rs) >= 10) refresh_secs = atoi(rs);
    if (pthread_create(&th, NULL, refresher, NULL)) { say("could not start the refresh thread: off"); return; }
    pthread_detach(th);

    /* apply: vtable first (harmless alone), then the hook, then the gates */
    orig_get = (get_fn_t)*gslot;
    orig_set = (set_fn_t)*sslot;
    if (set_prot(gslot, sizeof(void *), PROT_READ | PROT_WRITE) ||
        set_prot(sslot, sizeof(void *), PROT_READ | PROT_WRITE)) { say("vtable is not writable: off"); return; }
    *gslot = (void *)my_get;
    *sslot = (void *)my_set;
    set_prot(gslot, sizeof(void *), PROT_READ);
    set_prot(sslot, sizeof(void *), PROT_READ);

    int hooked = 0;
    while (hooked < plan.nhooks && !install_hook(bias + plan.hooks[hooked].va, &plan.hooks[hooked])) hooked++;
    if (hooked < plan.nhooks) {
        /* undo the hooks already placed: a half-hooked load path must never run un-gated */
        for (int i = 0; i < hooked; i++) write_code(bias + plan.hooks[i].va, plan.hooks[i].bytes, plan.hooks[i].len);
        /* put the stubs back: without the hook nothing may reach the callback un-gated */
        set_prot(gslot, sizeof(void *), PROT_READ | PROT_WRITE);
        set_prot(sslot, sizeof(void *), PROT_READ | PROT_WRITE);
        *gslot = (void *)orig_get;
        *sslot = (void *)orig_set;
        set_prot(gslot, sizeof(void *), PROT_READ);
        set_prot(sslot, sizeof(void *), PROT_READ);
        say("could not hook the load callback: off");
        return;
    }
    for (int i = 0; i < plan.npatches; i++) {
        struct patch *p = &plan.patches[i];
        if (write_code(bias + p->va, p->repl, p->len)) say("could not remove gate %d (%s)", i, strerror(errno));
    }
    active = 1;
    say("on: %d dedicated-server exits removed, %d fetch result reads hooked, base data kept in ptero_addons.offline_sim",
        plan.npatches, plan.nhooks);
}
