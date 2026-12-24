// LD_PRELOAD for the KiCad of files_test.py, which sees and simulates with it what a release build offers no other way to:
//  - prints the texts of labels, so the info bar's messages, to stderr: "[label] TIME TEXT"
//  - tells where a button or menu entry is: the file $KICAD_BED/ask holds its label, $KICAD_BED/answer gets a line
//    "X Y WIDTH HEIGHT<tab>TITLE OF ITS WINDOW" in root pixels for each one that is on the screen
//  - a write beyond the limit on the file size (prlimit) fails with an error, as on a full disk, and doesn't end the process
//  - while the file $BADREAD holds "eio NAME" or "silent NAME", fread() of files whose path ends with NAME stops half-way,
//    with or without an error.  "after N NAME": silently, and only from the (N+1)th time on that one is read from its start,
//    as when another program begins to write it again in the middle of a load
// GTK is found at run time: nothing to link with, no headers needed.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <unistd.h>

#define GTK(result, name, ...) static result (*name)(__VA_ARGS__); if (!name) name = dlsym(RTLD_DEFAULT, #name)

typedef struct List { void* data; struct List* next; } List;
typedef struct { const char* label; FILE* out; void* top; } Search;

static void look(void* widget, void* data)
{
    Search* s = data;
    GTK(unsigned long, gtk_label_get_type, void);
    GTK(unsigned long, gtk_container_get_type, void);
    GTK(int, g_type_check_instance_is_a, void*, unsigned long);
    GTK(int, gtk_widget_get_mapped, void*);
    GTK(int, gtk_widget_is_sensitive, void*);
    GTK(const char*, gtk_label_get_text, void*);
    GTK(int, gtk_widget_translate_coordinates, void*, void*, int, int, int*, int*);
    GTK(int, gtk_widget_get_allocated_width, void*);
    GTK(int, gtk_widget_get_allocated_height, void*);
    GTK(void*, gtk_widget_get_window, void*);
    GTK(int, gdk_window_get_origin, void*, int*, int*);
    GTK(const char*, gtk_window_get_title, void*);
    GTK(void, gtk_container_forall, void*, void (*)(void*, void*), void*);

    if (!gtk_widget_get_mapped(widget)) return;
    if (g_type_check_instance_is_a(widget, gtk_label_get_type()) && gtk_widget_is_sensitive(widget)
        && !strcmp(gtk_label_get_text(widget), s->label))
    {
        int x = 0, y = 0, left = 0, top = 0;
        const char* title = gtk_window_get_title(s->top);
        gtk_widget_translate_coordinates(widget, s->top, 0, 0, &x, &y);
        gdk_window_get_origin(gtk_widget_get_window(s->top), &left, &top);
        fprintf(s->out, "%d %d %d %d\t%s\n", left + x, top + y, gtk_widget_get_allocated_width(widget),
                gtk_widget_get_allocated_height(widget), title ? title : "");
    }
    if (g_type_check_instance_is_a(widget, gtk_container_get_type())) gtk_container_forall(widget, look, data);
}

static int answer(void* unused)
{
    char ask[4096], to[4096], part[4110], label[256];
    const char* bed = getenv("KICAD_BED");
    snprintf(ask, sizeof ask, "%s/ask", bed);
    int fd = access(ask, F_OK) ? -1 : 0;
    FILE* f = fd < 0 ? 0 : fopen(ask, "r");
    if (!f) return 1;
    char* got = fgets(label, sizeof label, f);
    fclose(f);
    unlink(ask);
    if (!got) return 1;
    snprintf(to, sizeof to, "%s/answer", bed);
    snprintf(part, sizeof part, "%s.part", to);
    Search s = { label, fopen(part, "w"), 0 };
    if (!s.out) return 1;
    GTK(List*, gtk_window_list_toplevels, void);
    GTK(void, g_list_free, List*);
    List* all = gtk_window_list_toplevels();
    for (List* l = all; l; l = l->next) { s.top = l->data; look(s.top, &s); }
    g_list_free(all);
    fclose(s.out);
    rename(part, to);
    return 1;
}

static void say(const char* s)
{
    static int started;
    if (!started && getenv("KICAD_BED"))
    {
        started = 1;
        GTK(unsigned, g_timeout_add, unsigned, int (*)(void*), void*);
        g_timeout_add(50, answer, 0);
    }
    if (!s || strlen(s) < 6) return;
    struct timeval t; gettimeofday(&t, 0);
    fprintf(stderr, "[label] %ld.%03ld ", t.tv_sec, t.tv_usec / 1000);
    for (; *s; s++) fputc(*s == '\n' ? ' ' : *s, stderr);
    fputc('\n', stderr); fflush(stderr);
}

#define WRAP(name) void name(void* l, const char* s) \
{ static void (*f)(void*, const char*); if (!f) f = dlsym(RTLD_NEXT, #name); say(s); f(l, s); }
WRAP(gtk_label_set_text)
WRAP(gtk_label_set_label)
WRAP(gtk_label_set_markup)
WRAP(gtk_label_set_text_with_mnemonic)
WRAP(gtk_label_set_markup_with_mnemonic)

static size_t (*real_fread)(void*, size_t, size_t, FILE*);
static int (*real_ferror)(FILE*);

static int bad(FILE* f, int start)  // 0 not concerned, 1 silent, 2 eio.  start: it is about to be read from its start
{
    static char last[256];
    static int reads;
    static const char* flag;
    if (!flag && !(flag = getenv("BADREAD"))) flag = "";
    if (!*flag || access(flag, F_OK) || fileno(f) < 0) return 0;
    char text[256] = "", link[64], path[4096];
    snprintf(link, sizeof link, "/proc/self/fd/%d", fileno(f));
    ssize_t n = readlink(link, path, sizeof path - 1);
    FILE* c = n > 0 ? fopen(flag, "r") : 0;
    if (!c) return 0;
    path[n] = 0;
    real_fread(text, 1, sizeof text - 1, c);
    fclose(c);
    char* name = strchr(text, ' ');
    if (!name) return 0;
    size_t l = strlen(++name), p = strlen(path);
    if (*text == 'a')
    {
        if (strcmp(text, last)) { strcpy(last, text); reads = 0; }
        long n = strtol(name, &name, 10);
        l = strlen(++name);
        if (p < l || strcmp(path + p - l, name)) return 0;
        reads += start;
        return reads > n;
    }
    return !l || p < l || strcmp(path + p - l, name) ? 0 : *text == 'e' ? 2 : 1;
}

size_t fread(void* to, size_t size, size_t count, FILE* f)
{
    if (!real_fread) real_fread = dlsym(RTLD_NEXT, "fread");
    if (size && count && bad(f, ftell(f) == 0))
    {
        struct stat s;
        fstat(fileno(f), &s);
        long at = ftell(f), end = s.st_size / 2;
        if (at >= end) return 0;
        if ((size_t)(end - at) < size * count) count = (end - at) / size;
        if (!count) return 0;
    }
    return real_fread(to, size, count, f);
}

int ferror(FILE* f)
{
    if (!real_ferror) real_ferror = dlsym(RTLD_NEXT, "ferror");
    if (!real_fread) real_fread = dlsym(RTLD_NEXT, "fread");
    return bad(f, 0) == 2 || real_ferror(f);
}

__attribute__((constructor)) static void start(void) { signal(SIGXFSZ, SIG_IGN); }
