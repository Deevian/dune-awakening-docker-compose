/*
 * Tests for offline_sim.c against a real Postgres (DUNE_OFFLINE_SIM_PG).
 * Builds the library source in directly so the internals are reachable:
 *   cc -O2 -o test_offline_sim test_offline_sim.c -ldl -lpthread
 * The probe below mirrors the game's load callback at the hook site:
 *     mov r15, [rbx+0x78]      ; the finished fetch task   (hooked: 8 bytes)
 *     lea rdi, [r15+0x20]
 *     call errcheck            ; error pointer at [rdi+0x20] -> skip the result
 *     movzx r13d, byte ptr [r15+0x50]
 * with caller-saved registers and the red zone loaded across the detour.
 */
#include "offline_sim.c"

#include <assert.h>

int fake_errcheck(char *p) { return *(void **)(p + 0x20) != NULL; }

/* returns "found" (0/1), 100 when the game would take the error path, -1 when
 * the detour disturbed a register or the red zone */
extern long probe(void *holder);
extern char probe_site[];
__asm__(
    ".text\n.globl probe\n.type probe,@function\nprobe:\n"
    "  push %rbx\n  push %r12\n  push %r13\n  push %r14\n  push %r15\n"
    "  xor %r12, %r12\n"
    "  mov %rdi, %rbx\n"
    "  mov $0x1111, %rcx\n  mov $0x2222, %rdx\n  mov $0x3333, %rsi\n"
    "  mov $0x4444, %r8\n  mov $0x5555, %r9\n  mov $0x6666, %r10\n  mov $0x7777, %r11\n"
    "  mov $0x8888, %rax\n"
    "  movq $0x9999, -64(%rsp)\n"           /* something live in the red zone */
    ".globl probe_site\nprobe_site:\n"
    "  .byte 0x4c,0x8b,0x7b,0x78\n"        /* mov r15, [rbx+0x78] */
    "  .byte 0x49,0x8d,0x7f,0x20\n"        /* lea rdi, [r15+0x20] */
    "  push %rax\n  xor %rax, %rax\n"
    "  cmp $0x1111, %rcx\n  setne %al\n  or %rax, %r12\n"
    "  cmp $0x2222, %rdx\n  setne %al\n  or %rax, %r12\n"
    "  cmp $0x3333, %rsi\n  setne %al\n  or %rax, %r12\n"
    "  cmp $0x4444, %r8\n  setne %al\n  or %rax, %r12\n"
    "  cmp $0x5555, %r9\n  setne %al\n  or %rax, %r12\n"
    "  cmp $0x6666, %r10\n  setne %al\n  or %rax, %r12\n"
    "  cmp $0x7777, %r11\n  setne %al\n  or %rax, %r12\n"
    "  pop %rax\n"
    "  cmp $0x8888, %rax\n  setne %al\n  movzx %al, %rax\n  or %rax, %r12\n"
    "  cmpq $0x9999, -64(%rsp)\n  setne %al\n  movzx %al, %rax\n  or %rax, %r12\n"
    "  lea 0x20(%r15), %rax\n  cmp %rax, %rdi\n  setne %al\n  movzx %al, %rax\n  or %rax, %r12\n"
    "  cmp $0, %r12\n  jne 3f\n"
    "  call fake_errcheck\n"
    "  test %al, %al\n  jne 1f\n"
    "  movzx 0x50(%r15), %r13d\n"
    "  mov %r13, %rax\n  jmp 2f\n"
    "1: mov $100, %rax\n  jmp 2f\n"
    "3: mov $-1, %rax\n"
    "2: pop %r15\n  pop %r14\n  pop %r13\n  pop %r12\n  pop %rbx\n  ret\n");

/* W's inline copy: frame in r15, task in r12 (the lea needs a SIB byte) */
extern long probe2(void *holder);
extern char probe2_site[];
__asm__(
    ".text\n.globl probe2\n.type probe2,@function\nprobe2:\n"
    "  push %rbx\n  push %r12\n  push %r13\n  push %r14\n  push %r15\n"
    "  mov %rdi, %r15\n"
    "  mov $0x1111, %rcx\n  mov $0x5555, %r9\n  movq $0x9999, -64(%rsp)\n"
    ".globl probe2_site\nprobe2_site:\n"
    "  .byte 0x4d,0x8b,0x67,0x78\n"        /* mov r12, [r15+0x78] */
    "  .byte 0x49,0x8d,0x7c,0x24,0x20\n"   /* lea rdi, [r12+0x20] */
    "  xor %rbx, %rbx\n"
    "  cmp $0x1111, %rcx\n  setne %bl\n  mov %rbx, %r13\n"
    "  cmp $0x5555, %r9\n  setne %bl\n  or %rbx, %r13\n"
    "  cmpq $0x9999, -64(%rsp)\n  setne %bl\n  or %rbx, %r13\n"
    "  lea 0x20(%r12), %rax\n  cmp %rax, %rdi\n  setne %bl\n  or %rbx, %r13\n"
    "  cmp $0, %r13\n  jne 3f\n"
    "  call fake_errcheck\n"
    "  test %al, %al\n  jne 1f\n"
    "  .byte 0x45,0x0f,0xb6,0x7c,0x24,0x50\n"  /* movzx r15d, byte ptr [r12+0x50] */
    "  mov %r15, %rax\n  jmp 2f\n"
    "1: mov $100, %rax\n  jmp 2f\n"
    "3: mov $-1, %rax\n"
    "2: pop %r15\n  pop %r14\n  pop %r13\n  pop %r12\n  pop %rbx\n  ret\n");

/* an error object like the stub's: virtual slot 1 deletes it */
static int destroyed;
static void err_dtor0(void *self) { (void)self; }
static void err_delete(void *self) { destroyed++; free(self); }
static void (*err_vtable[2])(void *) = {err_dtor0, err_delete};
static void *make_error(void) { void **e = malloc(16); e[0] = err_vtable; return e; }

/* stand-ins for the game's stubs */
static char *stub_task;
static int stub_fails = 1;
static void *fake_get(void *ret, void *self, int64_t id) {
    (void)self; (void)id;
    stub_task = calloc(1, 0x100);
    stub_task[0x50] = 1;  /* what the real stub leaves: "found", zero timestamps ... */
    if (stub_fails) *(void **)(stub_task + 0x40) = make_error();  /* ... and a "not implemented" error */
    *(void **)ret = stub_task;
    return ret;
}
static int64_t set_seen;
static void *fake_set(void *ret, void *self, int64_t id, int64_t a, int64_t b) {
    (void)self; (void)a; (void)b;
    set_seen = id;
    return ret;
}

static int via_inline;  /* 0: the callback's copy, 1: W's inline copy */
static long load(char *task) {
    char holder[0x100] = {0};
    *(char **)(holder + 0x78) = task;
    return via_inline ? probe2(holder) : probe(holder);
}

static void wait_flushed(void) {
    for (int i = 0; i < 60; i++) {
        pthread_mutex_lock(&qlock);
        int n = qlen;
        pthread_mutex_unlock(&qlock);
        if (!n) { usleep(200000); return; }
        usleep(100000);
    }
    assert(!"writer never flushed");
}

int main(void) {
    conninfo = getenv("DUNE_OFFLINE_SIM_PG");
    assert(conninfo && "set DUNE_OFFLINE_SIM_PG");
    assert(load_pq() == 0);

    /* the plan as the game has it, pointed at the probe */
    plan.r_found = 0x50; plan.r_a = 0x58; plan.r_b = 0x60;
    plan.err_slot = 0x40; plan.err_extra = 0x48;
    struct hook h1 = {(uintptr_t)probe_site, {0}, 8, 15}, h2 = {(uintptr_t)probe2_site, {0}, 9, 12};
    memcpy(h1.bytes, probe_site, 8);
    memcpy(h2.bytes, probe2_site, 9);
    orig_get = fake_get;
    orig_set = fake_set;

    /* baseline, before hooking: a failed task takes the error path, a good one is read */
    char *t0 = calloc(1, 0x100);
    t0[0x50] = 1;
    assert(load(t0) == 1);
    *(void **)(t0 + 0x40) = make_error();
    assert(load(t0) == 100);

    via_inline = 1; assert(load(t0) == 100); via_inline = 0;
    assert(install_hook(h1.va, &h1) == 0 && install_hook(h2.va, &h2) == 0);
    assert(memcmp(probe_site, h1.bytes, 8) != 0 && memcmp(probe2_site, h2.bytes, 9) != 0);  /* now jmps */

    pthread_t th;
    assert(pthread_create(&th, NULL, writer, NULL) == 0);
    pthread_detach(th);

    int64_t now = (int64_t)time(NULL);
    int64_t id = 900000000000LL + (int64_t)getpid() * 1000 + (now % 1000);
    void *ret = NULL;

    /* 1. a task we never saw: untouched error path, found cleared */
    char *t1 = calloc(1, 0x100);
    t1[0x50] = 1;
    *(void **)(t1 + 0x40) = make_error();
    assert(load(t1) == 100 && t1[0x50] == 0 && destroyed == 0);
    printf("ok   unknown task keeps the stub's error; registers and red zone intact\n");

    /* 2. base without a saved row: same */
    my_get(&ret, NULL, id);
    assert(ret == stub_task);
    assert(load(stub_task) == 100 && destroyed == 0);
    printf("ok   base without saved data is skipped as before\n");

    /* 2b. a stub that did not fail and no data: must read as not found, never "found, zeros" */
    stub_fails = 0;
    my_get(&ret, NULL, id);
    assert(load(stub_task) == 0);
    stub_fails = 1;
    printf("ok   no data and no error reads as not found\n");

    /* 3. saved base: error disposed of like the game does, result filled in */
    my_set(&ret, NULL, id, 123456, now - 3600);
    assert(set_seen == id);  /* the original stub is still called */
    wait_flushed();
    my_get(&ret, NULL, id);
    assert(load(stub_task) == 1);
    assert(destroyed == 1 && *(void **)(stub_task + 0x40) == NULL && *(void **)(stub_task + 0x48) == NULL);
    assert(*(int64_t *)(stub_task + 0x58) == 123456 && *(int64_t *)(stub_task + 0x60) == now - 3600);
    printf("ok   saved base: error cleared, found with game 123456, unix now-3600\n");

    /* 3b. the same through W's inline copy (task in r12) */
    via_inline = 1;
    destroyed = 0;
    my_get(&ret, NULL, id);
    assert(load(stub_task) == 1 && destroyed == 1 && *(int64_t *)(stub_task + 0x58) == 123456);
    stub_fails = 0;                          /* the real stub: no error, "found" with zeros */
    my_get(&ret, NULL, id + 3);
    assert(load(stub_task) == 0);            /* no data: not found, never a zero-timestamp catch-up */
    my_get(&ret, NULL, id);
    assert(load(stub_task) == 1 && *(int64_t *)(stub_task + 0x60) == now - 3600);
    stub_fails = 1;
    via_inline = 0;
    printf("ok   W's inline copy (r12, SIB) is hooked the same way; registers intact\n");

    /* 4. a newer save wins, also while still queued */
    my_set(&ret, NULL, id, 222222, now - 60);
    my_get(&ret, NULL, id);
    assert(load(stub_task) == 1 && *(int64_t *)(stub_task + 0x58) == 222222);
    wait_flushed();
    printf("ok   newest save wins, also before it is written\n");

    /* 5. implausible data: skipped, error kept */
    my_set(&ret, NULL, id + 1, 5, now + 86400);
    wait_flushed();
    my_get(&ret, NULL, id + 1);
    assert(load(stub_task) == 100);
    my_set(&ret, NULL, id + 2, 5, 0);
    my_get(&ret, NULL, id + 2);
    assert(load(stub_task) == 100);
    printf("ok   future or missing timestamps are skipped\n");

    /* 6. each task is answered once */
    my_get(&ret, NULL, id);
    char *t6 = stub_task;
    assert(load(t6) == 1);
    *(void **)(t6 + 0x40) = make_error();
    t6[0x50] = 1;
    assert(load(t6) == 100);
    printf("ok   a task is only matched to its base once\n");

    /* 6b. "simulated up to now": every known base, from the newest plausible clock reference */
    assert(have_ref && ref_game == 222222 && ref_unix == now - 60);  /* the future save was not used */
    my_get(&ret, NULL, id + 5);                                      /* a base with no row yet */
    load(stub_task);
    sleep(1);
    int64_t t_refresh = (int64_t)time(NULL);
    assert(refresh_all("test") >= 2);
    flush_now();
    int64_t ga = 0, ub = 0;
    assert(lookup(id + 5, &ga, &ub));                                /* now has a row */
    assert(ub >= t_refresh && ub <= t_refresh + 1);
    assert(ga == 222222 + (ub - (now - 60)));
    assert(lookup(id, &ga, &ub) && ub >= t_refresh && ga == 222222 + (ub - (now - 60)));
    printf("ok   refresh stamps every known base (also one without a row) at the reference clock + elapsed\n");

    /* 6c. with farm_variables present, the clock comes from the database (universe time) */
    {
        PGconn *c = NULL; int w = 0;
        assert(pg_ready(&c, &w) == 0);
        pq.clear(pq.exec(c, "DROP TABLE IF EXISTS farm_variables"));
        pq.clear(pq.exec(c, "CREATE TABLE farm_variables (universe_time_timestamp timestamp, down_time_accumulation bigint)"));
        /* world started 1000 s ago, 200 s of it banked as downtime -> clock about 800 */
        pq.clear(pq.exec(c, "INSERT INTO farm_variables VALUES ((now() at time zone 'UTC') - interval '1000 seconds', 200000000)"));
        cwarned = 0;
        assert(refresh_all("test") >= 2);
        flush_now();
        int64_t g = 0, u = 0;
        assert(lookup(id, &g, &u));
        assert(g >= 799 && g <= 802);
        pq.clear(pq.exec(c, "DROP TABLE farm_variables"));
        pq.finish(c);
    }
    printf("ok   the game clock comes from farm_variables when it is there\n");

    /* 7. the row really is in Postgres */
    PGconn *c = NULL; int w = 0;
    assert(pg_ready(&c, &w) == 0);
    char q[200];
    snprintf(q, sizeof q, "SELECT game_time FROM ptero_addons.offline_sim WHERE actor_id = %lld", (long long)id);
    PGresult *r = pq.exec(c, q);
    assert(r && pq.resultStatus(r) == PGRES_TUPLES_OK && pq.ntuples(r) == 1);
    assert(atoll(pq.getvalue(r, 0, 0)) > 0);
    pq.clear(r);
    snprintf(q, sizeof q, "DELETE FROM ptero_addons.offline_sim WHERE actor_id BETWEEN %lld AND %lld",
             (long long)id, (long long)id + 5);
    pq.clear(pq.exec(c, q));
    printf("ok   row stored in ptero_addons.offline_sim\n");
    printf("all tests passed\n");
    return 0;
}
