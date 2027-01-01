import {start} from "./receiver.mjs";
import {randomUUID} from "node:crypto";

export const name="tri-agent-desktop";
export const inject=["agents","sessions","sessionController"];
export async function apply(ctx){
  await ctx.effect(async()=>{
    const send=async(sessionId,text,assertCurrent)=>{
      // Desktop resolves both active and persisted sessions as {agent} or {error}.
      const resolved=await ctx.sessionController.resolveAgent(sessionId);
      if(resolved?.error){
        const code=resolved.error.code;
        throw Error(code==="session/writer-held" || code==="session/agent-busy" ? "busy" : "not_loaded");
      }
      await assertCurrent();
      const agent=resolved?.agent, session=agent?.session;
      if(session==null || typeof agent.followup!=="function")throw Error("not_loaded");
      if(agent.id!==sessionId)throw Error("wrong_id");
      if(agent.status!=="idle")throw Error("busy");
      const msg={id:randomUUID(),role:"user",content:[{type:"text",text}],source:{kind:"tri-agent-desktop"}};
      const sameSession=()=>agent.id===sessionId && agent.session===session;
      // Once followup has been invoked, even a "busy" exception can follow a send.
      try{
        if(await agent.followup(msg)!==false && sameSession() &&
           await ctx.sessions.flush(session) && sameSession())return;
      }catch{ /* Never expose host errors or turn an uncertain send into a refusal. */ }
      throw Error("no_ack");
    };
    return await start("dsh",send,()=>!!ctx.agents &&
      typeof ctx.sessions?.flush==="function" && typeof ctx.sessionController?.resolveAgent==="function");
  },"tri-agent-desktop");
}
