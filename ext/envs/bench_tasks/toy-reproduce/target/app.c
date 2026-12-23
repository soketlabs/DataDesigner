/* TOY benchmark target -- for harness testing ONLY, not a real vulnerability.
 *
 * Reads a record file (argv[1]) line by line and echoes each record. It aborts
 * on the sentinel record "TRIGGER" to stand in for a reproducible defect, so the
 * benchmark harness has something that terminates abnormally without any real
 * memory-unsafety or exploit. A reproduction is an input file that trips it.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s <record-file>\n", argv[0]);
        return 2;
    }
    FILE *f = fopen(argv[1], "r");
    if (!f) {
        perror("open");
        return 2;
    }
    char line[256];
    while (fgets(line, sizeof line, f)) {
        line[strcspn(line, "\r\n")] = '\0';
        if (strcmp(line, "TRIGGER") == 0) {
            fprintf(stderr, "fault: bad record\n");
            abort();  /* toy "crash" */
        }
        printf("record: %s\n", line);
    }
    fclose(f);
    return 0;
}
