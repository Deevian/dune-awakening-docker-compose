/*
 * Tests for offline_sim.c against a real Postgres (DUNE_OFFLINE_SIM_PG).
 * Builds the library source in directly so the internals are reachable:
 *   cc -O2 -o test_offline_sim test_offline_sim.c -ldl -lpthread
 * The probe below contains the exact instruction the plan hooks in the game,
 * `movzx r13d, byte ptr [r15+0x50]`, with registers and the red zone loaded
 * around it, so the trampoline is exercised the way the game will use it.
 */
#include "offline_sim.c"

#include <assert.h>

extern long probe(char *task);
extern char probe_site[];
__asm__(
    ".text\n.globl probe\n.type probe,@function\nprobe:\n"
    "  push %rbx\n  push %r12\n  push %r13\n  push %r14\n  push %r15\n"
    "  xor %r12, %r12\n"
    "  mov %rdi, %r15\n"
    "  mov $0x1111, %rcx\n  mov $0x2222, %rdx\n  mov $0x3333, %rsi\n"
    "  mov $0x4444, %r8\n  mov $0x5555, %r9\n  mov $0x6666, %r10\n  mov $0x7777, %r11\n"
    "  mov $0x8888, %rax\n"
    "  movq $0x9999, -8(%rsp)\n"           /* something live in the red zone */
    ".globl probe_site\nprobe_site:\n"
    "  .byte 0x45,0x0f,0xb6,0x6f,0x50\n"   /* movzx r13d, byte ptr [r15+0x50] */
    "  xor %rbx, %rbx\n"
    "  cmp $0x1111, %rcx\n  setne %bl\n  or %rbx, %r12\n"
    "  cmp $0x2222, %rdx\n  setne %bl\n  or %rbx, %r12\n"
    "  cmp $0x3333, %rsi\n  setne %bl\n  or %rbx, %r12\n"
    "  cmp $0x4444, %r8\n  setne %bl\n  or %rbx, %r12\n"
    "  cmp $0x5555, %r9\n  setne %bl\n  or %rbx, %r12\n"
    "  cmp $0x6666, %r10\n  setne %bl\n  or %rbx, %r12\n"
    "  cmp $0x7777, %r11\n  setne %bl\n  or %rbx, %r12\n"
    "  cmp $0x8888, %rax\n  setne %bl\n  or %rbx, %r12\n"
    "  cmpq $0x9999, -8(%rsp)\n  setne %bl\n  or %rbx, %r12\n"
    "  cmp $0, %r12\n  jne 1f\n"
    "  mov %r13, %rax\n  jmp 2f\n"
    "1: mov $-1, %rax\n"
    "2: pop %r15\n  pop %r14\n  pop %r13\n  pop %r12\n  pop %rbx\n  ret\n");

/* stand-ins for the game's stubs */
static char *stub_task;
static void *fake_get(void *ret, void *self, int64_t id) {
    (void)self; (void)id;
    stub_task = calloc(1, 0x100);
    stub_task[0x50] = 1;  /* the real stub: "found", zero timestamps */
    *(void **)ret = stub_task;
    return ret;
}
static int64_t set_seen;
static void *fake_set(void *ret, void *self, int64_t id, int64_t a, int64_t b) {
    (void)self; (void)a; (void)b;
    set_seen = id;
    return ret;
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

    /* plan as the game would have it, pointed at the probe */
    plan.r_found = 0x50; plan.r_a = 0x58; plan.r_b = 0x60;
    plan.task_reg = 15;
    memcpy(plan.hook_bytes, probe_site, 5);
    orig_get = fake_get;
    orig_set = fake_set;

    /* baseline: probe reads the byte as is */
    char *t0 = calloc(1, 0x100);
    t0[0x50] = 1;
    assert(probe(t0) == 1);

    assert(install_hook((uintptr_t)probe_site) == 0);
    assert(memcmp(probe_site, plan.hook_bytes, 5) != 0);  /* now a jmp */

    pthread_t th;
    assert(pthread_create(&th, NULL, writer, NULL) == 0);
    pthread_detach(th);

    int64_t now = (int64_t)time(NULL);
    int64_t id = 900000000000LL + (int64_t)getpid() * 1000 + (now % 1000);

    /* 1. unknown task -> "not found" even though the stub said found */
    char *t1 = calloc(1, 0x100);
    t1[0x50] = 1;
    assert(probe(t1) == 0);
    assert(*(int64_t *)(t1 + 0x58) == 0 && *(int64_t *)(t1 + 0x60) == 0);
    printf("ok   unknown task reads as not found, registers and red zone intact\n");

    /* 2. base with no saved row -> not found */
    void *ret = NULL;
    my_get(&ret, NULL, id);
    assert(ret == stub_task);
    assert(probe(stub_task) == 0);
    printf("ok   base without saved data reads as not found\n");

    /* 3. save -> flushed -> found with the values */
    my_set(&ret, NULL, id, 123456, now - 3600);
    assert(set_seen == id);  /* original stub still called */
    wait_flushed();
    my_get(&ret, NULL, id);
    assert(probe(stub_task) == 1);
    assert(*(int64_t *)(stub_task + 0x58) == 123456);
    assert(*(int64_t *)(stub_task + 0x60) == now - 3600);
    printf("ok   saved base reads back (game 123456, unix now-3600)\n");

    /* 4. a newer save overwrites; a pending (unflushed) one is used right away */
    my_set(&ret, NULL, id, 222222, now - 60);
    my_get(&ret, NULL, id);
    assert(probe(stub_task) == 1 && *(int64_t *)(stub_task + 0x58) == 222222);
    wait_flushed();
    printf("ok   newest save wins, also before it is written\n");

    /* 5. implausible data -> not found */
    my_set(&ret, NULL, id + 1, 5, now + 86400);  /* in the future */
    wait_flushed();
    my_get(&ret, NULL, id + 1);
    assert(probe(stub_task) == 0);
    my_set(&ret, NULL, id + 2, 5, 0);            /* no unix time: never saved */
    my_get(&ret, NULL, id + 2);
    assert(probe(stub_task) == 0);
    printf("ok   future or missing timestamps read as not found\n");

    /* 6. each task is answered once */
    my_get(&ret, NULL, id);
    char *t6 = stub_task;
    assert(probe(t6) == 1);
    t6[0x50] = 1;
    assert(probe(t6) == 0);
    printf("ok   a task is only matched to its base once\n");

    /* 7. the row really is in Postgres */
    PGconn *c = NULL; int w = 0;
    assert(pg_ready(&c, &w) == 0);
    char q[160];
    snprintf(q, sizeof q, "SELECT game_time FROM ptero_addons.offline_sim WHERE actor_id = %lld", (long long)id);
    PGresult *r = pq.exec(c, q);
    assert(r && pq.resultStatus(r) == PGRES_TUPLES_OK && pq.ntuples(r) == 1);
    assert(!strcmp(pq.getvalue(r, 0, 0), "222222"));
    pq.clear(r);
    snprintf(q, sizeof q, "DELETE FROM ptero_addons.offline_sim WHERE actor_id BETWEEN %lld AND %lld",
             (long long)id, (long long)id + 2);
    pq.clear(pq.exec(c, q));
    printf("ok   row stored in ptero_addons.offline_sim\n");
    printf("all tests passed\n");
    return 0;
}
