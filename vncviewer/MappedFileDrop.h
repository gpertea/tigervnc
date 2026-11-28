#ifndef TIGERVNC_MAPPED_FILE_DROP_H
#define TIGERVNC_MAPPED_FILE_DROP_H

// The bridge is opt-in and carries file metadata outside the RFB stream.
bool mappedFileDropEnabled();
void submitMappedFileDrop(const char* data, int length, int x, int y);

#endif
