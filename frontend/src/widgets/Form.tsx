import type { WidgetItem } from "./registry";
import { Shell, useAnswer } from "./common";
import { FieldInputs, parseSchema, useFields, Values, type Field } from "./fields";

export { parseSchema };

export function Form({ item, args, fields, interactive }: { item: WidgetItem; args: Record<string, unknown>; fields: Field[]; interactive: boolean }) {
  const { disabled, submit } = useAnswer(item, interactive);
  const message = String(args.message);
  const form = useFields(item.id, fields);

  if (item.answer !== undefined) {
    return (
      <Shell widget="form">
        <p className="lq-widget-message">{message}</p>
        <Values fields={fields} values={item.answer?.values} />
      </Shell>
    );
  }

  const onSubmit = (el: HTMLFormElement) => {
    if (disabled) return;
    const { values } = form.read(el);
    if (values) submit({ values });
  };

  return (
    <Shell widget="form">
      <form
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          onSubmit(e.currentTarget);
        }}
      >
        <fieldset className="lq-widget-group" disabled={!interactive || disabled}>
          <legend className="lq-widget-message">{message}</legend>
          <FieldInputs {...form} />
        </fieldset>
        <div className="lq-widget-actions">
          <button type="submit" className="lq-btn lq-btn-primary" disabled={disabled}>
            Submit
          </button>
        </div>
      </form>
    </Shell>
  );
}
