#ifndef TIGERVNC_MAPPED_FILE_DROP_H
#define TIGERVNC_MAPPED_FILE_DROP_H

// The bridge is opt-in and carries file metadata outside the RFB stream.
bool mappedFileDropEnabled();
class Fl_Widget;
void* installMappedFileDrag(Fl_Widget* viewport);
void removeMappedFileDrag(void* controller);

#endif
