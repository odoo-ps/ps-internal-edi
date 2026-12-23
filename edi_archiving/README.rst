=============
EDI Archiving
=============

The synchronizations of the integrations are removed after the number of days set on each integration
(``edi_base``). With this module, an integration can archive them first, in the Documents app.

On the integration, tab *Processing*, check **Archive Synchronizations** and choose the **Archive Folder**
(a folder of the Documents app). Each time old synchronizations are removed, one zip is stored in the folder,
named ``EDI <integration> <first date> - <last date>.zip``, with for each synchronization a folder holding:

-   ``synchronization.json``: its state, counts, dates, errors, the content received or the records sent,
    the todo of the mapper, and its logs
-   the exchanged data attached to it (received files, API answers), if any

When the archive cannot be created, the synchronizations are kept, and archived next time.

Upgrade from 19.0
=================

In 19.0, this module archived (``active`` unchecked, content emptied) then deleted the old
synchronizations, after the durations and for the states set in the settings. In 20.0, ``edi_base``
removes them after the number of days set on each integration (successful ones, failed ones), and this
module stores them in the Documents app before. The 19.0 settings are not migrated: set the number of
days and the archive folder on the integrations.
