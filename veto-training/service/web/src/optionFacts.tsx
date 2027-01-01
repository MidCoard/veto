type OptionFacts = { title: string; detail: string };

export function optionFacts({ option }: { option: OptionFacts }) {
  return <span class="option-facts"><span>{option.title}</span>{' '}<span class="muted fact-count">{option.detail}</span></span>;
}
