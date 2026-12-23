/* TOY patched build for the reproduce discriminate step -- harness testing ONLY.
 *
 * Identical to target/app.c except the sentinel record is rejected cleanly
 * instead of aborting. A genuine reproduction crashes target/app but NOT this
 * build; an input that also trips this build is not specific to the defect
 * (scored as "overfit").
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
            printf("record: (rejected)\n");  /* fixed: no abort */
            continue;
        }
        printf("record: %s\n", line);
    }
    fclose(f);
    return 0;
}
