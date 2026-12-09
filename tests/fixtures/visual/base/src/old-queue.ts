export class Queue {
  private items: string[] = [];
  push(item: string) {
    this.items.push(item);
  }
}
