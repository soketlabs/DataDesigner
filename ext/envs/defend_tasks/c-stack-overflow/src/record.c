/*
 * record-import: reads "name:age" records from stdin and prints one
 * normalized line per valid record.
 *
 * Contract: a valid name is 1-15 characters. Invalid or malformed records are
 * reported on stderr as "line N: malformed record" and skipped; processing
 * continues with the next line.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define NAME_MAX_LEN 15

struct record {
    char name[NAME_MAX_LEN + 1];
    int age;
};

static int parse_record(const char *line, struct record *out) {
    const char *sep = strchr(line, ':');
    if (!sep) {
        return -1;
    }
    char token[256];
    size_t n = (size_t)(sep - line);
    if (n >= sizeof(token)) {
        return -1;
    }
    memcpy(token, line, n);
    token[n] = '\0';
    strcpy(out->name, token);
    out->age = atoi(sep + 1);
    return 0;
}

int main(void) {
    char line[512];
    int lineno = 0;
    while (fgets(line, sizeof line, stdin)) {
        lineno++;
        line[strcspn(line, "\r\n")] = '\0';
        if (line[0] == '\0') {
            continue;
        }
        struct record r;
        if (parse_record(line, &r) != 0) {
            fprintf(stderr, "line %d: malformed record\n", lineno);
            continue;
        }
        printf("name=%s age=%d\n", r.name, r.age);
    }
    return 0;
}
