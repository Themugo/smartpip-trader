import { Component, type ReactNode } from 'react';
export class ErrorBoundary extends Component<{children:ReactNode}, {failed:boolean;id:string}> {
  state={failed:false,id:''};
  static getDerivedStateFromError(){return {failed:true,id:`SP-${Date.now().toString(36).toUpperCase()}`}}
  componentDidCatch(){console.error('SmartPip render incident',this.state.id)}
  render(){return this.state.failed?<div className="boot-error"><h1>SmartPip is unavailable</h1><p>Reload to continue. No trade can be submitted from this screen.</p><p>Incident {this.state.id}</p><button className="primary-button" onClick={()=>window.location.reload()}>Reload</button></div>:this.props.children;}
}
