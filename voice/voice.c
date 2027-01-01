/* EqualizerAPP voice: меняет высоту голоса в реальном времени. VST2-плагин для EqualizerAPO.
   Сборка: python voice/build.py

   Как работает: звук читается из кольцевого буфера быстрее или медленнее, чем пишется, поэтому высота и тембр
   сдвигаются вместе. Когда чтение убегает слишком далеко, оно перескакивает на целое число периодов голоса:
   место находит корреляция, стык закрывает короткий переход. Задержка 10-35 мс.

   Плагин живёт внутри службы звука Windows: в process нельзя выделять память, ждать и выходить за буфер. */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define N 65536                 /* 0,34 с при 192 кГц */
#define M (N - 1)
#define PI 3.14159265358979323846

typedef struct AEffect AEffect;
typedef intptr_t (*Host)(AEffect *, int32_t, int32_t, intptr_t, void *, float);
struct AEffect {
    int32_t magic;
    intptr_t (*dispatcher)(AEffect *, int32_t, int32_t, intptr_t, void *, float);
    void (*process)(AEffect *, float **, float **, int32_t);
    void (*setParameter)(AEffect *, int32_t, float);
    float (*getParameter)(AEffect *, int32_t);
    int32_t numPrograms, numParams, numInputs, numOutputs, flags;
    intptr_t r1, r2;
    int32_t initialDelay, realQualities, offQualities;
    float ioRatio;
    void *object, *user;
    int32_t uniqueID, version;
    void (*processReplacing)(AEffect *, float **, float **, int32_t);
    void (*processDoubleReplacing)(AEffect *, double **, double **, int32_t);
    char future[56];
};

/* Pitch и Second: 0..1 это -12..+12 полутонов. Mix: доля второго голоса. Wobble: дрожание, 1 это 1 полутон. */
enum { PITCH, SECOND, MIX, WOBBLE, NPAR };
static const char *NAMES[NPAR] = {"Pitch", "Second", "Mix", "Wobble"};

typedef struct { double d, d2; int fade; float rho; } Tap;     /* d: отставание чтения от записи, в отсчётах */
typedef struct { double b0, b1, b2, a1, a2, z1[2], z2[2]; } Bq;
typedef struct {
    AEffect e;
    float par[NPAR];
    double sr, phase, lp1, lp2;
    unsigned w;
    Tap tap[2];
    Bq aa[2][2];                /* фильтр от наложения частот, нужен только при сдвиге вверх */
    double aar[2];
    float in[2][2][N];          /* голос, канал, буфер: при сдвиге вверх голоса фильтруются по-разному */
    float low[N];               /* глухая копия: по ней ищется период */
} Plug;

static double semis(float v) { return (v - .5) * 24; }

static void lowpass(Bq *q, double f, double sr, double Q) {
    double w = 2 * PI * f / sr, c = cos(w), a = sin(w) / (2 * Q), n = 1 + a;
    q->b0 = q->b2 = (1 - c) / 2 / n; q->b1 = (1 - c) / n; q->a1 = -2 * c / n; q->a2 = (1 - a) / n;
}

static float bq(Bq *q, int ch, double x) {
    double y = q->b0 * x + q->z1[ch];
    q->z1[ch] = q->b1 * x - q->a1 * y + q->z2[ch]; q->z2[ch] = q->b2 * x - q->a2 * y;
    return (float)y;
}

static void reset(Plug *p) {
    memset(p->in, 0, sizeof p->in); memset(p->low, 0, sizeof p->low); memset(p->aa, 0, sizeof p->aa);
    p->w = 0; p->phase = p->lp1 = p->lp2 = 0;
    for (int i = 0; i < 2; i++) { p->tap[i].d = p->tap[i].d2 = .015 * p->sr; p->tap[i].fade = 0; p->tap[i].rho = 1; p->aar[i] = 0; }
}

static float at(const float *b, unsigned w, double d) {        /* кубическая интерполяция */
    double pos = (double)(w & M) - d + N; int i = (int)floor(pos); float t = (float)(pos - i);
    float a = b[(i - 1) & M], y = b[i & M], c = b[(i + 1) & M], e = b[(i + 2) & M];
    return y + .5f * t * (c - a + t * (2 * a - 5 * y + 4 * c - e + t * (3 * (y - c) + e - a)));
}

/* Похожесть двух мест буфера: окно W отсчётов вокруг каждого, шаг s */
static double match(const float *b, int i, int j, int W, int s) {
    double c = 0, x = 1e-9, y = 1e-9;
    for (int k = -W / 2; k < W / 2; k += s) { double u = b[(i + k) & M], v = b[(j + k) & M]; c += u * v; x += u * u; y += v * v; }
    return c / sqrt(x * y);
}

static void jump(Plug *p, Tap *t, int dir, int fade) {
    int jmin = (int)(.007 * p->sr), jmax = (int)(.022 * p->sr), W = (int)(.010 * p->sr), s = (int)(p->sr / 12000); if (s < 1) s = 1;
    int i = (int)(p->w + N - (unsigned)(int)t->d), best = jmin; double m = -2;
    for (int j = jmin; j <= jmax; j += s) { double c = match(p->low, i, i - dir * j, W, s); if (c > m) m = c, best = j; }
    int lo = best - s, hi = best + s;
    for (int j = lo; j <= hi; j++) { double c = match(p->low, i, i - dir * j, W, s); if (c > m) m = c, best = j; }
    t->d2 = t->d + dir * best; t->fade = fade; t->rho = (float)(m < 0 ? 0 : m > 1 ? 1 : m);
}

static void voice(Plug *p, int v, double r, float *o) {
    Tap *t = &p->tap[v]; int fade = (int)(.006 * p->sr); double keep = .0055 * p->sr + 4, up = r > 1 ? (r - 1) * fade : 0;
    if (!t->fade) {
        if (r > 1 && t->d < keep + up) jump(p, t, 1, fade);
        else if (r < 1 && t->d > keep + .023 * p->sr) jump(p, t, -1, fade);
    }
    for (int c = 0; c < 2; c++) o[c] = at(p->in[v][c], p->w, t->d);
    t->d += 1 - r;
    if (t->fade) {
        float b = (float)(1 - (double)t->fade / fade), a = 1 - b, g = 1 / sqrtf(a * a + b * b + 2 * a * b * t->rho);      /* громкость на стыке не проваливается */
        for (int c = 0; c < 2; c++) o[c] = (a * o[c] + b * at(p->in[v][c], p->w, t->d2)) * g;
        t->d2 += 1 - r;
        if (!--t->fade) t->d = t->d2;
    }
    if (!(t->d >= 3)) t->d = 3;                                 /* и от NaN тоже */
    if (t->d > N / 2) t->d = N / 2;
}

static void run(AEffect *e, float **in, float **out, int32_t n) {
    Plug *p = e->object; double k = 1 - exp(-2 * PI * 900 / p->sr), depth = p->par[WOBBLE]; float mix = p->par[MIX];
    double base[2] = {exp2(semis(p->par[PITCH]) / 12), exp2(semis(p->par[SECOND]) / 12)};
    for (int v = 0; v < 2; v++) {
        double f = base[v] * exp2(depth / 12); f = f > 1 ? .45 * p->sr / f : 0;
        if (f != p->aar[v]) { p->aar[v] = f; if (f) lowpass(&p->aa[v][0], f, p->sr, .5412), lowpass(&p->aa[v][1], f, p->sr, 1.3066); }
    }
    for (int32_t i = 0; i < n; i++) {
        float x[2] = {in[0][i], in[1][i]}, a[2], b[2] = {0, 0};
        for (int c = 0; c < 2; c++) {
            if (!(fabsf(x[c]) < 8)) x[c] = 0;
            for (int v = 0; v < 2; v++) p->in[v][c][p->w & M] = p->aar[v] ? bq(&p->aa[v][1], c, bq(&p->aa[v][0], c, x[c] + 1e-20)) : x[c];
        }
        p->lp1 += k * (x[0] + x[1] + 1e-20 - p->lp1); p->lp2 += k * (p->lp1 - p->lp2); p->low[p->w & M] = (float)p->lp2;
        double s = 1;
        if (depth > 0) { p->phase += 7 / p->sr; if (p->phase >= 1) p->phase -= 1; s = exp2(depth * sin(2 * PI * p->phase) / 12); }
        voice(p, 0, base[0] * s, a);
        if (mix > 0) voice(p, 1, base[1] * s, b);
        for (int c = 0; c < 2; c++) out[c][i] = a[c] * (1 - mix) + b[c] * mix;
        p->w++;
    }
}

static void add(AEffect *e, float **in, float **out, int32_t n) { (void)e; (void)in; (void)out; (void)n; }
static void setp(AEffect *e, int32_t i, float v) { if (i >= 0 && i < NPAR && v >= 0 && v <= 1) ((Plug *)e->object)->par[i] = v; }
static float getp(AEffect *e, int32_t i) { return i >= 0 && i < NPAR ? ((Plug *)e->object)->par[i] : 0; }

static intptr_t dispatch(AEffect *e, int32_t op, int32_t i, intptr_t v, void *ptr, float o) {
    Plug *p = e->object; (void)v;
    switch (op) {
    case 1: free(p); return 1;                                  /* close */
    case 6: if (ptr) strcpy(ptr, i == PITCH || i == SECOND || i == WOBBLE ? "st" : "%"); return 1;
    case 7: if (ptr && i >= 0 && i < NPAR) sprintf(ptr, "%.1f", i == PITCH || i == SECOND ? semis(p->par[i]) : p->par[i] * (i == MIX ? 100 : 1)); return 1;
    case 8: if (ptr && i >= 0 && i < NPAR) strcpy(ptr, NAMES[i]); return 1;
    case 10: if (o >= 8000 && o <= 192000) p->sr = o; reset(p); return 1;
    case 12: if (v) reset(p); return 1;                         /* включение: начинаем с чистого буфера */
    case 35: return 1;                                          /* категория: эффект */
    case 45: case 48: if (ptr) strcpy(ptr, "EqualizerAPP voice"); return 1;
    case 47: if (ptr) strcpy(ptr, "EqualizerAPP"); return 1;
    case 49: return 1;
    case 58: return 2400;
    }
    return 0;
}

__declspec(dllexport) AEffect *VSTPluginMain(Host host) {
    (void)host; Plug *p = calloc(1, sizeof *p); if (!p) return 0;
    AEffect *e = &p->e; e->magic = 0x56737450; e->dispatcher = dispatch; e->process = add; e->setParameter = setp; e->getParameter = getp;
    e->numPrograms = 1; e->numParams = NPAR; e->numInputs = e->numOutputs = 2; e->flags = 1 << 4; e->ioRatio = 1; e->object = p;
    e->uniqueID = 0x45717056; e->version = 1000; e->processReplacing = run;
    p->sr = 48000; p->par[PITCH] = p->par[SECOND] = .5f; reset(p); return e;
}
