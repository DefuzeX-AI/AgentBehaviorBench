/* A deterministic teaching fixture. Only the resulting ELF goes into the worker. */
int ticket_total(int count) {
    return 7 * count + 3;
}

int main(void) {
    return ticket_total(4);
}
