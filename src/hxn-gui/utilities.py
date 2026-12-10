import numpy as np
import traceback
import getpass
import platform
import socket
from datetime import datetime
from contextlib import contextmanager
from functools import wraps
from qtpy.QtWidgets import QProgressDialog, QMessageBox, QApplication
from qtpy.QtCore import Qt, QRunnable, QThreadPool, Slot as pyqtSlot, QObject, Signal as pyqtSignal

def format_error_report(action, exc, tb_text):
    rule = "=" * 60
    sub_rule = "-" * 60
    return "\n".join([
        rule,
        "HXN GUI Error Report",
        rule,
        f"Time    : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Action  : {action}",
        f"User    : {getpass.getuser()}",
        f"Host    : {socket.gethostname()}",
        f"Python  : {platform.python_version()}",
        sub_rule,
        f"Error   : {type(exc).__name__}: {exc}",
        sub_rule,
        "Traceback:",
        tb_text.rstrip(),
        rule,
    ])


ERROR_REPORT_HOOKS = []  # callables (action, exc, report_text), e.g. the GUI activity log; called for every error report


def show_error_report(parent, title, summary, action, exc):
    # Call from inside an except block so format_exc() has the active traceback.
    report = format_error_report(action, exc, traceback.format_exc())
    for hook in ERROR_REPORT_HOOKS:
        try:
            hook(action, exc, report)
        except Exception as hook_exc:  # a logging problem must never hide the error dialog
            print(f"[ERROR REPORT] hook failed: {hook_exc}")
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Critical)
    box.setWindowTitle(title)
    box.setText(f"{summary}:\n{exc}")
    box.setDetailedText(report)
    copy_button = box.addButton("Copy Error && Close", QMessageBox.ActionRole)
    box.addButton(QMessageBox.Close)
    box.exec_()
    if box.clickedButton() == copy_button:
        QApplication.clipboard().setText(report)


def with_motion_feedback(title="Motion", success_msg="Motion complete.", error_msg="Motion failed"):
    def decorator(func):
        @wraps(func)
        def wrapper(self, *args, **kwargs):
            progress = QProgressDialog("Motion in progress...", None, 0, 0, self)
            progress.setWindowTitle(title)
            progress.setWindowModality(Qt.NonModal)
            progress.setCancelButton(None)
            progress.show()
            QApplication.processEvents()  # Let the dialog render

            try:
                result = func(self, *args, **kwargs)
                QMessageBox.information(self, title, success_msg)
                return result
            except Exception as exc:
                progress.close()
                show_error_report(self, title, error_msg, f"{func.__name__} ({title})", exc)
            finally:
                progress.close()
        return wrapper
    return decorator


@contextmanager
def try_ignored(*exceptions):

    """ 
    usage;
    with try_ignored(Exception):
        funct(*arg, **kwarg)

    """
    try:
        yield
    except exceptions:
        print(f"{exceptions} occured; passing to next step")
        pass

def show_error_message_box(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as exc:
            show_error_report(None, "Error", "An error occurred", func.__name__, exc)
            return None
    return wrapper

def show_info_box(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as e:
            error_message = f"An error occurred: {str(e)}"
            QMessageBox.critical(None, "Error", error_message)
            pass
    return wrapper


def show_confirm_box(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        choice = QMessageBox.question(None,'Detector Motion Warning',
                                      "Make sure this motion is safe. \n Move?", QMessageBox.Yes |
                                      QMessageBox.No, QMessageBox.No)
        
        if choice == QMessageBox.Yes:
            return func(*args, **kwargs)
        else:
            return
    return wrapper

def try_except_pass(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as e:
            error_message = f"An error occurred: {str(e)}"
            print(error_message)
            pass
    return wrapper

@show_error_message_box
def parse_angle_range(str_scan_range,seperator = ":"):
    scan_numbers = []
    slist = str_scan_range.split(",")
    #print(slist)
    for item in slist:
        if seperator in item:
            slist_s, slist_e = item.split(seperator)[0],item.split(seperator)[1]
            
            if len(item.split(seperator)) == 2:
                spacing = int(abs(eval(slist_e)-eval(slist_s))+1)
                print(slist_s, slist_e,spacing)

            else:
                spacing = int(abs(eval(item.split(seperator)[2])+1))
                print(slist_s, slist_e,spacing)

            scan_numbers.extend(list(np.linspace(eval(slist_s),
                                    eval(slist_e), 
                                    spacing)))


        else:
            scan_numbers.append(eval(item))
    
    return scan_numbers



class WorkerSignals(QObject):
    finished = pyqtSignal()
    error = pyqtSignal(str)

class MotorWorker(QRunnable):
    def __init__(self, pvname, position, on_done=None):
        super().__init__()
        self.pvname = pvname
        self.position = position
        self.on_done = on_done
        self.signals = WorkerSignals()

    @pyqtSlot()
    def run(self):
        from epics import Motor
        try:
            motor = Motor(self.pvname)
            motor.move(self.position, wait=True)  # Blocking here, but not in GUI thread
            if self.on_done:
                self.on_done(motor, self.position)
            self.signals.finished.emit()
        except Exception as e:
            self.signals.error.emit(str(e))
