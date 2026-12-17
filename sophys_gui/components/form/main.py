from collections.abc import Callable
from math import floor
import time
import typing

import qtawesome as qta
from qtpy.QtCore import QEvent, Qt, Slot
from qtpy.QtWidgets import (
    QApplication,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
import typesentry

from sophys_gui.server.model import ServerModel

from ...functions import evaluateValue, read_yaml_file
from ..input import (
    SophysInputMotor,
    SophysSpinBox,
)
from .metadata import SophysMetadataForm
from .parameter_parsing import (
    get_python_type_from_annotation,
    get_widget_for_parameter,
    is_iterable,
    is_literal,
    is_parameter_required,
)


class SophysForm(QDialog):
    """
        Window for adding, editting and copying plans or instructions.


        Adding Item:

        .. image:: ./_static/form_add.png
            :width: 500
            :alt: Add Item Widget
            :align: center

        Editting/Copying Item:

        .. image:: ./_static/form_edit.png
            :width: 400
            :alt: Edit Item Widget
            :align: center

    """

    MAX_ROWS: int = 3
    MAX_COLS: int = 3

    def __init__(
        self,
        model: ServerModel,
        modal_mode: typing.Literal["add_plan", "add_instruction", "copy", "edit"],
        allowed_parameters_getter: Callable[[str], dict[str, typing.Any]],
        allowed_names_getter: Callable[[], list[str]],
        yml_file_path: str | None = None,
        environment_is_created: bool = True,
        metadata_updater: Callable[[str | None], str] | None = None,
        reading_order: typing.Literal["up_down", "down_up"] = "up_down",
    ):
        super().__init__()

        self._item_type = "instruction" if "instruction" in modal_mode else "plan"

        self._md_inline_widget = None
        self.md_widget = None

        self.parameter_input_widgets = {}
        self.plan_description_label = QLabel()

        self.model = model
        self.modal_mode = modal_mode

        self.allowed_parameters_getter = allowed_parameters_getter
        self.allowed_names_getter = allowed_names_getter

        self.yml_file_path = yml_file_path
        self._custom_configuration = read_yaml_file(self.yml_file_path)

        self.environment_is_created = environment_is_created

        self.autosave_metadata_form: SophysMetadataForm | None = None
        self.global_metadata_updater = metadata_updater

        self.reading_order = reading_order

        self._setup_ui()

    def keyPressEvent(self: QDialog, event: QEvent) -> None:  # noqa: N802
        """Override close dialog on pressing the Enter key."""
        if event.key() in {Qt.Key_Enter, Qt.Key_Return}:
            event.accept()
        else:
            super().keyPressEvent(event)

    def getHasParameters(self, value):
        """
            Detect if a value was inserted.
        """
        hasParam = bool(value) and value != "None"
        if hasParam and isinstance(value, str):
            hasParam = len(value) > 0
        return hasParam

    def handleSingleListValue(self, inputWid, key):
        """
            Transform the detector value to a list if there is only one.
        """
        widget = inputWid["widget"]
        strType = str(inputWid["type"]).lower()
        value = widget.currentText() if isinstance(widget, QComboBox) else widget.text()
        isIterable = any([item in strType for item in ["Sequence", "Iterable", "list", "object"]])
        isUnion = "union" in strType
        isDetector = inputWid["kind"] == "POSITIONAL_ONLY" or key == "detectors"
        if isDetector and isinstance(value, str) or (isIterable and not isinstance(value, list) and not isUnion):
            value = [value]
        return value

    def handleNonMotorTypes(self, valueList, widType):
        """
            Create a list for type with only one value.
        """
        if not isinstance(widType, list):
            try:
                len(widType) > 1
            except Exception:
                widType = [widType]
                valueList = [valueList]
        return valueList, widType

    def verifyValueType(self, valueList, widType):
        """
            Verify if the inserted value is valid.
        """
        curValueList, curWidType = self.handleNonMotorTypes(valueList, widType)
        value2Verify = []
        wid2Verify = []
        for idx, types in enumerate(curWidType):
            generic_type = str(types)
            if "typing.Literal" in generic_type or "list" in generic_type:
                continue
            wid2Verify.append(curWidType[idx])
            value2Verify.append(curValueList[idx])
        try:
            widTypeLen = len(wid2Verify)
            if widTypeLen == 0:
                return True
            return any([
                typesentry.Config().is_type(value, wid2Verify[idx-widTypeLen*floor(idx/widTypeLen)]) for idx, value in enumerate(value2Verify)
            ])
        except Exception:
            print("Couldn't verify:")
            print(value2Verify, type(value2Verify), wid2Verify)
        return False

    def getItemParameters(self):
        """
            Validate and format the item parameters into dictionary items.
        """
        inputValues = {
            "kwargs": {},
            "args": []
        }
        isValid = True
        for key, input_widget in self.parameter_input_widgets.items():
            parameter_type = input_widget["type"]
            is_required = input_widget["required"]

            value = self.handleSingleListValue(input_widget, key)
            hasParam = self.getHasParameters(value)
            if hasParam:
                if not isinstance(input_widget["widget"], QLineEdit):
                    value = evaluateValue(value)
                if is_literal(parameter_type) and not is_iterable(parameter_type):
                    value = str(value)
                validParam = self.verifyValueType(value, parameter_type)
                if validParam:
                    isDetectors = input_widget["kind"] == "POSITIONAL_ONLY"
                    isMotors = input_widget["kind"] == "VAR_POSITIONAL"
                    if isMotors:
                        inputValues["args"].extend(value)
                    elif isDetectors:
                        inputValues["args"].append(value)
                    else:
                        inputValues["kwargs"][key] = value
                else:
                    isValid = False
                    exception = "001: Invalid Input type!!"
            elif is_required:
                isValid = False
                exception = "002: Missing required fields!!"
            if key == "md" and self.autosave_metadata_form is not None:
                if not hasParam:
                    inputValues["kwargs"]["md"] = {}
                inputValues["kwargs"]["md"].update(self.autosave_metadata_form.getValues())
                self.global_metadata_updater(self.autosave_metadata_form.getValues())
        if not isValid:
            raise Exception(exception)
        return inputValues

    def getItemMetadata(self, itemParameters):
        """
            Format item metadata dictionary.
        """
        metadata = {
            "item_type": self._item_type,
            "name": self._selected_item_name,
            "user": self.model._user_name,
            "user_group": self.model._user_group
        }
        metadata = metadata | itemParameters
        hasUid = "edit" in self.modal_mode
        if hasUid:
            metadata["item_uid"] = self._get_current_item_queue_information()["item_uid"]
        return metadata

    def addStopItem(self):
        allowed_parameters = self.model.get_allowed_instruction_parameters
        allowed_names = self.model.get_allowed_instruction_names
        form = SophysForm(self.model, "add_instruction", allowed_parameters, allowed_names)
        form._add_or_update_current_item_in_queue({"pos": "front"})

    def _setup_ui(self):
        self.setMaximumSize(1500, 1000)
        self.setWindowFlags(Qt.WindowStaysOnTopHint)

        self.group = QGroupBox()
        self.parameters_layout = QGridLayout()
        _layout = QVBoxLayout(self)

        if "add" in self.modal_mode:
            item_combobox, current_item = self._create_plan_header()
            _layout.addWidget(item_combobox)
        else:
            current_item = self._get_current_item_queue_information()["name"]
        self._change_current_item(current_item)

        _layout.addLayout(self.parameters_layout)

        self._dialog_buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        if "add" in self.modal_mode:
            button = self._dialog_buttons.addButton("Execute", QDialogButtonBox.ActionRole)
            button.setIcon(qta.icon("fa5s.play"))
            button.setEnabled(self.environment_is_created)
            button.clicked.connect(self._execute_item)
        self._dialog_buttons.accepted.connect(self._add_or_update_current_item_in_queue)
        self._dialog_buttons.rejected.connect(self.reject)

        _layout.addWidget(self._dialog_buttons)

        app = QApplication.instance()
        app.createPopup(self)

    def _create_plan_header(self) -> tuple[QGroupBox, str]:
        """
            Create combobox for choosing the plan or instruction to add.
            Only appear when creating a new plan or instruction.
        """
        group = QGroupBox()
        group.setMaximumHeight(150)
        group.setTitle(self._item_type)

        _layout = QGridLayout()
        group.setLayout(_layout)

        _item_selection_combobox = QComboBox()
        _item_selection_combobox.setEditable(True)
        _item_selection_combobox.completer().setCompletionMode(QCompleter.PopupCompletion)
        _item_selection_combobox.completer().setFilterMode(Qt.MatchContains)
        _item_selection_combobox.setInsertPolicy(QComboBox.NoInsert)

        self._add_allowed_names_to_combobox(_item_selection_combobox, self.allowed_names_getter())

        _item_selection_combobox.activated.connect(
            lambda idx: self._change_current_item(_item_selection_combobox.itemData(idx)))

        _layout.addWidget(_item_selection_combobox, 0, 0, 1, 5)
        _layout.addWidget(self.plan_description_label, 1, 0, 1, 4)

        if self._item_type == "plan" and self.global_metadata_updater is not None:
            metadata_btn = QPushButton("Metadata")
            metadata_btn.setIcon(qta.icon("fa5s.file-alt"))
            metadata_btn.clicked.connect(self._open_metadata_form)
            _layout.addWidget(metadata_btn, 1, 4, 1, 1)

        current_item_name = _item_selection_combobox.currentData()
        return group, current_item_name

    def _add_allowed_names_to_combobox(self, combobox: QComboBox, allowed_names: list[str]):
        for allowed_name in sorted(allowed_names):
            display_name = allowed_name
            if self._custom_configuration is not None:
                display_name = self._custom_configuration.get(allowed_name, {}).get("name", allowed_name)

            combobox.addItem(display_name, allowed_name)

    @Slot(str)
    def _change_current_item(self, current_item_name: str):
        """Update the current plan input parameters."""
        _allowed_parameters_for_item = None

        retry_count = 0
        while retry_count <= 5:
            _allowed_parameters_for_item = self.allowed_parameters_getter(name=current_item_name)
            if _allowed_parameters_for_item is not None:
                break

            time.sleep(0.2)

            retry_count += 1

        if _allowed_parameters_for_item is None:
            raise Exception(f"Failed to retrieve allowed parameters for item '{current_item_name}'.")

        self._selected_item_name = _allowed_parameters_for_item["name"]
        display_title = self._transform_item_name_if_needed(self._selected_item_name)

        group = QGroupBox()
        group.setTitle(display_title)

        _layout = QGridLayout()
        group.setLayout(_layout)

        if "description" in _allowed_parameters_for_item:
            self.plan_description_label.setText(_allowed_parameters_for_item["description"])

        if "parameters" in _allowed_parameters_for_item:
            parameters: list[dict] = _allowed_parameters_for_item["parameters"]

            self.parameter_input_widgets = {}

            if self._custom_configuration is not None:
                _configuration_for_plan = self._custom_configuration.get(self._selected_item_name)

            self._add_parameters_to_layout(parameters, _configuration_for_plan, _layout)
        else:
            _no_parameter_text = f"The selected item has no parameters (item type: {self._item_type})."
            _layout.addWidget(QLabel(_no_parameter_text))

        self._reset_parameters_layout(group)

    @Slot()
    def _open_metadata_form(self):
        self.autosave_metadata_form = SophysMetadataForm(self.global_metadata_updater, self.md_widget)
        self.autosave_metadata_form.exec()

    def _reset_parameters_layout(self, new_layout):
        """Update the parameters input layout."""
        self.group.deleteLater()
        self.parameters_layout.addWidget(new_layout)
        self.group = new_layout

    def _transform_item_name_if_needed(self, item_name: str) -> str:
        display_title = item_name
        if self._custom_configuration is not None:
            display_title = self._custom_configuration.get(item_name, {}).get("name", item_name)

        return display_title

    def _transform_parameter_title_if_needed(self, title: str) -> str:
        if self._custom_configuration is not None:
            _item_configuration = self._custom_configuration.get(self._selected_item_name, None)
            if _item_configuration is not None:
                custom_parameter_names = _item_configuration.get("param_names", {})

                _names_in_group = custom_parameter_names.get(self.group_name)
                return _names_in_group.get(title, title)

        return title

    def _add_parameters_to_layout(self, parameters: list[dict], _layout: QGridLayout, configuration: dict | None = None):
        def _find_parameter_with_name(name: str) -> dict:
            return next(filter(lambda _d: _d["name"] == name, parameters))

        self._md_inline_widget = None

        parameter_display_names: dict[str, str | dict] = {}
        if configuration is not None:
            parameter_display_names = configuration.get("param_names", {})

        if len(parameter_display_names) == 0:
            parameter_display_names = {_p["name"]: _p["name"] for _p in parameters}

        if all(isinstance(v, dict) for v in parameter_display_names.values()):
            _group_positions = [0,0]
            for group_name, group_parameters in parameter_display_names.items():
                assert isinstance(group_parameters, dict)  # NOTE: Only to appease type-checking

                self.group_name = group_name

                _group_container = QGroupBox(self.group_name)
                _group_layout = QGridLayout()
                _group_container.setLayout(_group_layout)

                _position_within_group = [0, 0]
                for parameter_real_name, _ in group_parameters.items():
                    parameter_information = _find_parameter_with_name(parameter_real_name)

                    self._create_parameter_widget_with_layout(parameter_information, _position_within_group, _group_layout)

                _layout.addWidget(_group_container, *_group_positions, 1, 1)

                _group_positions[1] += 1
                if _group_positions[1] > self.MAX_COLS - 1:
                    _group_positions[0] += 1
                    _group_positions[1] = 0
        else:
            _position_within_group = [0, 0]

            for parameter_real_name, _ in parameter_display_names.items():
                parameter_information = _find_parameter_with_name(parameter_real_name)

                self._create_parameter_widget_with_layout(parameter_information, _position_within_group, _layout)

            # Add the 'md' parameter as the last widget on the layout
            if self._md_inline_widget is not None:
                display_title = self._transform_parameter_title_if_needed("md")

                _layout.addWidget(
                    QLabel(display_title),
                    _position_within_group[0],
                    _position_within_group[1],
                    1,
                    1,
                )
                _layout.addWidget(
                    self._md_inline_widget,
                    _position_within_group[0] + 1,
                    _position_within_group[1],
                    2 * self.MAX_ROWS - _position_within_group[0] + 1,
                    1,
                )

    def _create_parameter_widget_with_layout(self, parameter_information: dict, current_position: list[int], layout: QGridLayout):
        self._create_parameter_widget(parameter_information, current_position, layout)

        if self.reading_order == "up_down":
            if current_position[0] >= 2 * self.MAX_ROWS:
                current_position[0] = 0
                current_position[1] += 2
        else:
            if current_position[1] >= self.MAX_ROWS - 1:
                current_position[1] = 0
                current_position[0] += 1
            else:
                current_position[1] += 1
                current_position[0] -= 2

    def _create_parameter_widget(self, parameter_information: dict, current_position: list[int], layout: QGridLayout):
        title_widget, widget_type, widget_ctor_arguments = get_widget_for_parameter(
            parameter_information["name"],
            parameter_information,
            run_engine_model=self.model,
        )
        widget = widget_type(**widget_ctor_arguments)

        if widget_type is SophysSpinBox:
            widget.setMaximumHeight(50)
        if widget_type is not SophysInputMotor:
            tooltip_message = self._get_tooltip_for_parameter(parameter_information)
            widget.setToolTip(tooltip_message)

        if parameter_information["name"] == "md":
            self.md_widget = widget

        self._fill_existing_or_default_values(widget, parameter_information)

        title = title_widget.text()
        if title == "md":
            # Leave it for adding as the last parameter
            self._md_inline_widget = widget
        else:
            layout.addWidget(title_widget, *current_position, 1, 1)
            current_position[0] += 1

            stretch = 1 if widget is not self.md_widget else 6 - current_position[0]
            layout.addWidget(widget, *current_position, stretch, 1)
            current_position[0] += 1

        input_type = get_python_type_from_annotation(parameter_information.get("annotation", {}).get("type", "typing.Any"))

        self.parameter_input_widgets[title] = {
            "widget": widget,
            "required": is_parameter_required(parameter_information),
            "type": input_type,
            "kind": parameter_information["kind"]["name"]
        }

    def _get_tooltip_for_parameter(self, parameter_information: dict) -> str:
        """
            Get the parameter description for the input tooltip.
        """
        if "description" not in parameter_information:
            return ""

        description = parameter_information["description"]
        try:
            _extra_information_index = description.index("-.-")
            description = description[:_extra_information_index]
        except Exception:
            pass

        return description

    def _fill_existing_or_default_values(self, parameter_widget: QWidget, parameter_information: dict):
        """Handle default or existing values when opening the form."""
        self._fill_default_values(parameter_widget, parameter_information)

        if "add" in self.modal_mode:
            return

        parameter_name = parameter_information["name"]
        current_item_queue_information = self._get_current_item_queue_information()

        item = None
        if "kwargs" in current_item_queue_information:
            kwargs = current_item_queue_information["kwargs"]
            if parameter_name in kwargs:
                item = kwargs[parameter_name]
        if "args" in current_item_queue_information and item is None:
            item = self._get_varargs_parameter(current_item_queue_information["args"], parameter_name)

        if item is not None:
            self._set_widget_value(parameter_widget, item)

    def _fill_default_values(self, parameter_widget: QWidget, parameter_information: dict):
        """Set the widget default value if it has one."""

        if isinstance(parameter_widget, (QLineEdit, SophysSpinBox)):
            default = "" if isinstance(parameter_widget, QLineEdit) else 0
            if "default" in parameter_information:
                default = parameter_information["default"]

            parameter_widget.setPlaceholderText(default)
        elif isinstance(parameter_widget, QComboBox):
            if "default" in parameter_information:
                parameter_widget.setCurrentText(parameter_information["default"])

    def _get_current_item_queue_information(self) -> dict:
        """Get the item metadata if it already exists."""
        _item_uid = self.model._selected_queue_item_uids[0]
        _item_position_in_queue = self.model.queue_item_uid_to_pos(_item_uid)

        return self.model._plan_queue_items[_item_position_in_queue]

    def _get_varargs_parameter(self, varargs, parameter_name):
        """
            Format the '*args' list parameter into the "Detectors" and "Motors" input widgets.
        """
        item = None

        if parameter_name == "detectors":
            item = varargs[0]
        elif parameter_name == "args":
            varargs = varargs.copy()
            if isinstance(varargs[0], list):
                varargs.pop(0)
            item = varargs

        return item

    def _set_widget_value(self, widget: QWidget, value: typing.Any):
        """Set the widget value if it already has one."""
        if isinstance(widget, QComboBox):
            widget.setCurrentText(str(value))
        elif hasattr(widget, "setText"):
            widget.setText(str(value))
        else:
            widget.setValue(value)

    def _execute_item(self):
        """Execute only the created plan or instruction in this exact instant."""
        if self._selected_item_name != "queue_stop":
            self.addStopItem()
        self._add_or_update_current_item_in_queue({"pos": "front"})
        self.model.queue_start()

    def _add_or_update_current_item_in_queue(self, add_parameters: dict | None = None):
        """Add or update the queue item."""
        item_parameters = self.getItemParameters()
        item_queue_information = self.getItemMetadata(item_parameters)

        if "edit" in self.modal_mode:
            self.model.queue_item_update(item=item_queue_information)
        else:
            self.model.queue_item_add(item=item_queue_information, params=add_parameters)

        self.accept()
