export class ApiClient {
  constructor(private base: string) {}

  async fetchUser(id: string): Promise<User> {
    return request(this.base + "/users/" + id);
  }
}

export function request(url: string): Promise<any> {
  return fetch(url).then((r) => r.json());
}

interface User { id: string }
